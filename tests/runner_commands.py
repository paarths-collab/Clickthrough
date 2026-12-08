"""Which lines of a job log the GitHub Actions runner would act on as workflow commands.

A model of ActionCommand.cs and ActionCommandManager.cs in https://github.com/actions/runner:
the "::name ...::data" form after leading whitespace is trimmed; the legacy "##[name ...]data"
form anywhere in a line; only registered command names; and ::stop-commands::TOKEN, after which
nothing is processed until the line ::TOKEN:: (or ##[TOKEN]). It decides what tests expect,
so it errs towards treating a line as a command.
"""
import re
import subprocess

REGISTERED = frozenset({'warning', 'error', 'notice', 'debug', 'group', 'endgroup', 'add-mask', 'echo',
                        'add-matcher', 'remove-matcher', 'stop-commands', 'set-output', 'save-state',
                        'add-path', 'set-env'})
SED = re.compile(r"^\s*(sed -e 's/##.*?)\s*\\?\s*$", re.M)


def parse(line, registered):
    """(name, data) when the runner would read `line` as a command, else None."""
    trimmed = line.lstrip()
    if trimmed.startswith('::'):
        end = trimmed.find('::', 2)
        if end > 2:
            name = trimmed[2:end].split(' ', 1)[0]
            if name in registered:
                return name, trimmed[end + 2:]
    start = line.find('##[')
    if start >= 0:
        end = line.find(']', start)
        if end > start + 3:
            name = line[start + 3:end].split(' ', 1)[0]
            if name in registered:
                return name, line[end + 1:]
    return None


def processed(log):
    """The commands the runner would act on, in order, as (name, data)."""
    done, token, registered = [], None, set(REGISTERED)
    for line in log.splitlines():
        command = parse(line, registered)
        if command is None:
            continue
        name, data = command
        if token is not None:
            if name == token:
                registered.discard(token)
                done.append(('resume', token))
                token = None
            continue
        if name == 'stop-commands':
            token = data
            registered.add(token)
        done.append((name, data))
    return done


def neutralise(script, lines):
    """Run the `sed -e 's/##...` line of a workflow step on `lines`; its output."""
    match = SED.search(script)
    assert match, 'no neutralising sed in the step'
    done = subprocess.run(['bash', '-c', match.group(1) + ' "$@"', 'sed', '/dev/stdin'], input=''.join(lines),
                          text=True, capture_output=True, check=True)
    return done.stdout
