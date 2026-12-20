"""Build provenance: the app that answers a test is a build of the source being checked.

A receipt is bound to the content of the checkout (ct_core.identity). That says nothing about the app that
answered the test: a release image, a stale container or a dev server that did not reload can serve old code
while the checkout holds new code. This module closes that gap in five steps, after SLSA build provenance
(https://slsa.dev/provenance/v1):

1. Fingerprint: copy the product files (what identity() hashes: tracked and untracked files Git does not ignore,
   uncommitted changes included) into a snapshot folder, and hash the copy with identity()'s formula.
2. Build: run the project's own build command (`run.build.command`) in that snapshot.
3. Identify: record the artifact the command made (`run.build.artifact` prints it, such as a Docker image id)
   in a provenance record (an in-toto Statement with an SLSA v1 predicate) under .clickthrough/builds/.
4. Verify: before and after each test, ask what answers the target (`run.build.served`); it must be that artifact.
5. Bind: the receipt records the source hash, the artifact, what answered before and after, and the hash of the
   provenance record; ct_core.build_receipt_problem checks them.

Anything that cannot be established makes the run refuse or the pass not count: Clickthrough then cannot tell.
Nothing here is cached: every build copies and hashes the whole snapshot, and every run asks again what answers.
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ct_core import (BUILD_BUILDER, BUILD_TYPE, BUILDS, CURRENT_BUILD, IGNORED, atomic_json, build_spec_problem,
                     content_digest, digest, directory_value, identity, product_files)

LOOPBACK = {'127.0.0.1', 'localhost', '::1'}
PROBE_SECONDS = 60


class BuildProblem(ValueError):
    """Why the build that answers cannot be established."""


def now():
    return datetime.now(timezone.utc).isoformat()


def copy_file(source, copy):
    """Copy one file or link; returns its value in the fingerprint, read from the copy."""
    copy.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target = os.readlink(source)
        os.symlink(target, copy)
        return 'symlink:' + target
    shutil.copyfile(source, copy)
    shutil.copymode(source, copy)
    return content_digest(copy)  # what was copied, not what the checkout holds now


def copy_directory(root, name, source, copy):
    """Copy a listed directory and return its value with the formula of ct_core.directory_value: a nested
    repository (a checked-out submodule) by its own snapshot, a submodule that is not checked out by the commit
    Git records for it (nothing to copy, as in the checkout), any other folder by the files copied from it."""
    copy.mkdir(parents=True, exist_ok=True)
    top = subprocess.run(['git', '-C', str(source), 'rev-parse', '--show-toplevel'], capture_output=True)
    if top.returncode == 0 and Path(os.fsdecode(top.stdout).strip()).resolve() == source.resolve():
        nested, _ = snapshot(source, copy, project_root=False)
        head = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], capture_output=True)
        return 'repo:' + (head.stdout.decode().strip() if head.returncode == 0 else 'none') + ':' + nested
    value = directory_value(source, name, lambda *args: subprocess.run(['git', '-C', str(root), *args],
                                                                         capture_output=True))
    if not value.startswith('dir:'):
        return value  # a submodule that is not checked out: its recorded commit, no files
    h = hashlib.sha256()
    for directory, dirs, files in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED)
        for f in sorted(files):
            file = Path(directory) / f
            relative = file.relative_to(source)
            h.update(str(relative).encode() + b'\0' + copy_file(file, copy / relative).encode() + b'\0')
    return 'dir:' + h.hexdigest()


def snapshot(root, dest, project_root=True):
    """Copy the product files of root into dest and return (sha256, file count): the hash of the copy, with the
    formula of ct_core.identity, so it equals identity(root) while the checkout holds the same content.
    project_root is False for a nested repository, as in identity."""
    root, dest = Path(root).resolve(), Path(dest)
    names = product_files(root, project_root)
    h = hashlib.sha256()
    for name in names:
        source, copy = root / name, dest / name
        if source.is_symlink():
            value = copy_file(source, copy)
        elif source.is_dir():
            value = copy_directory(root, name, source, copy)
        elif source.is_file():
            value = copy_file(source, copy)
        else:
            value = 'deleted'
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    return h.hexdigest(), len(names)


def run_shell(command, cwd, env, timeout, stdout):
    """Run a shell command in its own process group; stop the whole group on timeout. Returns the exit code."""
    process = subprocess.Popen(command, shell=True, cwd=cwd, env=env, stdout=stdout, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise BuildProblem(f'`{command}` did not finish within {timeout:g} s and was stopped')


def one_line(command, cwd, env, what):
    """The single non-empty line a command prints, or BuildProblem."""
    try:
        result = subprocess.run(command, shell=True, cwd=cwd, env=env, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=PROBE_SECONDS)
    except subprocess.TimeoutExpired:
        raise BuildProblem(f'{what} `{command}` did not finish within {PROBE_SECONDS} s')
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if result.returncode != 0 or len(lines) != 1:
        detail = (result.stderr.strip().splitlines() or [''])[-1][:200]
        raise BuildProblem(f'{what} `{command}` must exit 0 and print one line; it exited {result.returncode} and '
                           f'printed {len(lines)} line(s)' + (f' ({detail})' if detail else ''))
    return lines[0]


def publishes(ports, port):
    """Whether a `docker ps` Ports column publishes host port `port` (127.0.0.1:3101->3000/tcp, 0.0.0.0:80-81->80/tcp)."""
    for part in ports.split(','):
        part = part.strip()
        if '->' not in part:
            continue
        host_port = part.split('->', 1)[0].rsplit(':', 1)[-1]
        low, _, high = host_port.partition('-')
        if low.isdigit() and (int(low) <= port <= int(high) if high.isdigit() else int(low) == port):
            return True
    return False


def served_by_docker(base_url):
    """(image id, container id) of the one running container that publishes the base URL's local port."""
    parts = urlsplit(base_url)
    if parts.hostname not in LOOPBACK:
        raise BuildProblem(f'run.build.served is docker, but the base URL {base_url} is not on this machine '
                           f'({", ".join(sorted(LOOPBACK))}), so the container that answers it cannot be found')
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    try:
        listing = subprocess.run(['docker', 'ps', '--no-trunc', '--format', '{{.ID}}\t{{.Ports}}'],
                                 capture_output=True, text=True, timeout=PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BuildProblem(f'could not list running containers with `docker ps`: {exc}')
    if listing.returncode != 0:
        raise BuildProblem('`docker ps` failed: ' + (listing.stderr.strip().splitlines() or [''])[-1][:200])
    containers = [line.split('\t', 1)[0] for line in listing.stdout.splitlines()
                  if '\t' in line and publishes(line.split('\t', 1)[1], port)]
    if len(containers) != 1:
        raise BuildProblem(f'{len(containers)} running containers publish port {port} of {base_url}; exactly one '
                           'must, so that the build answering it is known')
    inspect = subprocess.run(['docker', 'inspect', '--format', '{{.Image}}', containers[0]],
                             capture_output=True, text=True, timeout=PROBE_SECONDS)
    image = inspect.stdout.strip()
    if inspect.returncode != 0 or not image:
        raise BuildProblem(f'could not read the image of container {containers[0][:12]} with `docker inspect`')
    return image, containers[0]


def served(spec, base_url, root):
    """{'identity': what answers the base URL, ...detail}, asked now; BuildProblem when it cannot be told."""
    if not base_url:
        raise BuildProblem('the target has no base URL, so what answers the test cannot be asked')
    if spec['served'] == 'docker':
        image, container = served_by_docker(base_url)
        return {'identity': image, 'container': container}
    env = {**os.environ, 'CT_BASE_URL': base_url, 'CT_PROJECT_ROOT': str(root)}
    return {'identity': one_line(spec['served'], root, env, 'run.build.served')}


def read_current(root):
    """(record, current) of the latest build, or BuildProblem saying how to make one."""
    root = Path(root)
    pointer = root / CURRENT_BUILD
    if not pointer.is_file():
        raise BuildProblem('no build of this source is recorded: run `ct.py build`, start what it built, then rerun')
    try:
        current = json.loads(pointer.read_text())
        relative = current['record']
        if not isinstance(relative, str) or not relative.startswith(BUILDS + '/') or '..' in Path(relative).parts:
            raise ValueError('record path is not under ' + BUILDS)
        path = root / relative
        if digest(path) != current['record_sha256']:
            raise ValueError('the provenance record changed after ct.py build wrote it')
        record = json.loads(path.read_text())
        for key in ('build_id', 'source_sha256', 'artifact'):
            if not isinstance(record.get(key), str) or not record[key]:
                raise ValueError(f'the provenance record has no {key}')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BuildProblem(f'the latest build record cannot be used ({exc}): run `ct.py build` again')
    return record, current


def build(root, registry, base_url, timeout):
    """Snapshot, build, identify. Returns the provenance record; BuildProblem when the build cannot be recorded."""
    root = Path(root).resolve()
    problem = build_spec_problem(registry)
    if problem:
        raise BuildProblem(problem)
    spec = registry['run']['build']
    builds = root / BUILDS
    builds.mkdir(parents=True, exist_ok=True)
    # Snapshots are copies of the whole product, and records name artifacts on this machine, like the receipts
    # under .clickthrough/runs/: Git must not list any of it as untracked files of the project.
    ignore = builds / '.gitignore'
    if not ignore.is_file():
        ignore.write_text('# Clickthrough: source snapshots and build records of this machine (ct.py build).\n*\n')
    build_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    folder = builds / build_id
    src = folder / 'src'
    started = now()
    try:
        source_sha, count = snapshot(root, src)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    checkout = identity(root)
    if checkout['product_sha256'] != source_sha:
        shutil.rmtree(folder, ignore_errors=True)
        raise BuildProblem('the source changed while it was copied into the snapshot; nothing was built, run '
                           '`ct.py build` again once edits have stopped')
    env = {**os.environ, 'CT_SOURCE_SHA256': source_sha, 'CT_SNAPSHOT_DIR': str(src), 'CT_PROJECT_ROOT': str(root),
           'CT_BUILD_ID': build_id, **({'CT_BASE_URL': base_url} if base_url else {})}
    log = folder / 'build.log'
    with log.open('wb') as stream:
        code = run_shell(spec['command'], src, env, timeout, stream)
    if code != 0:
        raise BuildProblem(f'the build command exited with code {code}; nothing was recorded as built '
                           f'(log: {log.relative_to(root)})')
    artifact = one_line(spec['artifact'], src, env, 'run.build.artifact')
    finished = now()
    algorithm, _, value = artifact.partition(':')
    subject_digest = {algorithm: value} if value and algorithm.isalnum() else {'clickthrough-artifact': artifact}
    record = {
        'version': 1, 'build_id': build_id, 'source_sha256': source_sha, 'commit': checkout['commit'],
        'files': count, 'snapshot': str(src.relative_to(root)), 'command': spec['command'],
        'artifact_command': spec['artifact'], 'artifact': artifact, 'started': started, 'finished': finished,
        'log': str(log.relative_to(root)), 'log_sha256': digest(log),
        # The same facts as an in-toto Statement with an SLSA v1 provenance predicate, for tools that read it.
        'provenance': {
            '_type': 'https://in-toto.io/Statement/v1',
            'subject': [{'name': 'artifact', 'digest': subject_digest}],
            'predicateType': 'https://slsa.dev/provenance/v1',
            'predicate': {
                'buildDefinition': {
                    'buildType': BUILD_TYPE,
                    'externalParameters': {'command': spec['command'], 'artifact_command': spec['artifact']},
                    'resolvedDependencies': [{'uri': 'file:' + str(src.relative_to(root)),
                                              'digest': {'sha256': source_sha},
                                              'annotations': {'commit': checkout['commit'], 'files': count}}]},
                'runDetails': {'builder': {'id': BUILD_BUILDER},
                               'metadata': {'invocationId': build_id, 'startedOn': started, 'finishedOn': finished}}}},
    }
    record_path = folder / 'provenance.json'
    atomic_json(record_path, record)
    atomic_json(root / CURRENT_BUILD, {'build_id': build_id, 'record': str(record_path.relative_to(root)),
                                       'record_sha256': digest(record_path)})
    # Earlier snapshots are no longer what anything is checked against; their provenance records stay.
    for other in builds.iterdir():
        if other != folder and (other / 'src').is_dir() and not (other / 'src').is_symlink():
            shutil.rmtree(other / 'src', ignore_errors=True)
    return record


def verify_before(root, registry, base_url, product_sha256):
    """The build block for a receipt, before the test runs; BuildProblem (nothing runs) when the app that answers
    is not established to be a build of this exact source."""
    problem = build_spec_problem(registry)
    if problem:
        raise BuildProblem(problem)
    record, current = read_current(root)
    if record['source_sha256'] != product_sha256:
        raise BuildProblem(f'the source changed after the last build (built {record["source_sha256"][:12]}, now '
                           f'{product_sha256[:12]}): the app may still run the old code. Run `ct.py build`, start '
                           'what it built, then rerun')
    answer = served(registry['run']['build'], base_url, Path(root))
    if answer['identity'] != record['artifact']:
        raise BuildProblem(f'the app at {base_url} runs {answer["identity"][:80]}, not the build of this source '
                           f'({record["artifact"][:80]}, build {record["build_id"]}): start what `ct.py build` built, '
                           'or run it again, then rerun')
    return {'build_id': record['build_id'], 'record': current['record'], 'record_sha256': current['record_sha256'],
            'source_sha256': record['source_sha256'], 'artifact': record['artifact'],
            'served_before': answer['identity'], **({'container_before': answer['container']}
                                                    if 'container' in answer else {})}


def verify_after(root, registry, base_url, block):
    """Ask again after the test; returns the completed block, marked verified only if the same build answered."""
    block = dict(block)
    try:
        answer = served(registry['run']['build'], base_url, Path(root))
        block['served_after'] = answer['identity']
        if 'container' in answer:
            block['container_after'] = answer['container']
        if answer['identity'] != block['artifact']:
            block['problem'] = (f'the app changed while the test ran: it ran {block["artifact"][:80]} before and '
                                f'{answer["identity"][:80]} after')
    except BuildProblem as exc:
        block['problem'] = f'what answered after the test could not be asked: {exc}'
    block['verified'] = 'problem' not in block
    return block
