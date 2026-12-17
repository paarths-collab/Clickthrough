"""scripts/ct-watch.py: rerun what a change affects while you edit, and say only what the tools said."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import group_alive, read_ints, scaled, wait_for  # noqa: E402
from watch_fixture import SCRIPTS, command, git, make_project, receipts, run_all_by_hand, tool  # noqa: E402
import test_ct_affected_gate  # noqa: E402  (its READY project; a module, so its tests are not collected here)

FAST = ['--interval', '0.2', '--quiet', '0.5']
QUIET = 0.5


def no_further_cycle(watch, count):
    """Wait three quiet windows and check that no cycle beyond `count` appeared. Only absence is checked
    here, so a fixed wait is the test: nothing is decided about another process reaching a state."""
    time.sleep(3 * QUIET + 0.5)
    lines = watch.lines()
    if len(lines) != count:
        raise AssertionError(f'expected {count} cycle line(s), got {len(lines)}: {lines[count:]}')


def load_watch():
    spec = importlib.util.spec_from_file_location('ct_watch_under_test', SCRIPTS / 'ct-watch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def argparse_namespace(**values):
    """The arguments ct-watch.py parses by default, with `values` set."""
    import argparse
    defaults = dict(project='.', interval=0.2, quiet=0.0, select='affected', once=False, now=False, max_cycles=None,
                    jobs=1, timeout=300, deadline=None, change_interval=2, update=False, environment=None)
    return argparse.Namespace(**{**defaults, **values})


def edit(path, text):
    Path(path).write_text(text)


class Watch:
    """A running ct-watch.py whose JSON lines are read from a file outside the project."""

    def __init__(self, case, root, *args, env=None, run=True):
        outside = tempfile.TemporaryDirectory()
        case.addCleanup(outside.cleanup)
        self.out_path = Path(outside.name) / 'out.jsonl'
        self.err_path = Path(outside.name) / 'err.txt'
        argv = [sys.executable, str(SCRIPTS / 'ct-watch.py'), '--project', str(root), *FAST, *args]
        if run:
            argv += ['--update', '--environment', 'fixture', '--', *command()]
        with self.out_path.open('w') as out, self.err_path.open('w') as err:
            self.process = subprocess.Popen(argv, cwd=root, stdout=out, stderr=err,
                                            env={**os.environ, **(env or {})})
        case.addCleanup(self.close)
        # Ready once it has said it is watching (its starting state is then taken).
        wait_for(lambda: 'watching' in self.err_path.read_text(), 'ct-watch to start')

    def lines(self):
        return [json.loads(line) for line in self.out_path.read_text().splitlines() if line.strip()]

    def wait_lines(self, count, what=None, timeout=60):
        return wait_for(lambda: self.lines() if len(self.lines()) >= count else None,
                        what or f'{count} cycle line(s)', timeout=timeout)

    def stderr(self):
        return self.err_path.read_text()

    def close(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=scaled(40))
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def without_copied_verdicts(record):
    """The record with the gate's own words removed: what is left is the watcher's (and ct-parallel's) text."""
    record = json.loads(json.dumps(record))
    for holder in (record, record.get('batch') or {}):
        gate = holder.get('gate')
        if isinstance(gate, dict):
            gate.pop('verdict', None)
            gate.pop('errors', None)
        check = holder.get('change_check')
        if isinstance(check, dict):
            check.pop('statement', None)
    return record


class ProjectCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_project(Path(tmp.name))

    def runs(self):
        folder = self.root / '.clickthrough/runs'
        return sorted(p.name for p in folder.iterdir() if (p / 'run.json').is_file()) if folder.is_dir() else []


class ReportModeTest(ProjectCase):
    def test_cycle_copies_ct_affected_and_the_gate(self):
        run_all_by_hand(self.root)
        before = self.runs()
        watch = Watch(self, self.root, run=False)
        edit(self.root / 'src/a.js', 'edited\n')
        record = watch.wait_lines(1)[0]
        self.assertEqual(record['mode'], 'report')
        self.assertEqual(record['trigger']['paths'], ['src/a.js'])
        self.assertIs(record['trigger']['product_changed'], True)
        affected = json.loads(tool(self.root, 'ct-affected.py', '--since-receipts', '--json').stdout)
        self.assertEqual(record['selection'], affected)
        self.assertEqual(record['selection']['flows_to_run'], ['FA'])
        gate = json.loads(tool(self.root, 'ct-check.py', '--json').stdout)
        self.assertEqual(record['gate']['verdict'], gate['verdict'])
        self.assertEqual(self.runs(), before)   # report mode creates no run
        self.assertNotIn('READY', json.dumps(without_copied_verdicts(record)))
        status = json.loads((self.root / '.clickthrough/runs/watch/status.json').read_text())
        self.assertEqual(status, record)

    def test_edit_inside_a_nested_repository_starts_a_cycle(self):
        nested = self.root / 'vendor/lib'
        nested.mkdir(parents=True)
        edit(nested / 'x.js', 'one\n')
        git(nested, 'init', '-q')
        git(nested, 'add', '-A')
        git(nested, 'commit', '-qm', 'nested')
        watch = Watch(self, self.root, run=False)
        edit(nested / 'x.js', 'two, longer\n')
        record = watch.wait_lines(1)[0]
        self.assertIn('vendor/lib/x.js', record['trigger']['paths'])
        self.assertIs(record['trigger']['product_changed'], True)

    def test_ignored_runs_and_result_fields_are_not_changes(self):
        watch = Watch(self, self.root, run=False)
        (self.root / 'ignored').mkdir()
        edit(self.root / 'ignored/x.txt', 'x\n')
        (self.root / '.clickthrough/runs/r1').mkdir(parents=True)
        edit(self.root / '.clickthrough/runs/r1/note.txt', 'x\n')
        path = self.root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        data['flows'][0]['status'] = 'fail'
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        # Two edits inside one quiet window: one cycle names both.
        edit(self.root / 'src/a.js', 'edited\n')
        edit(self.root / 'src/b.js', 'edited\n')
        record = watch.wait_lines(1)[0]
        self.assertEqual(record['trigger']['paths'], ['src/a.js', 'src/b.js'])
        self.assertEqual(record['cycle'], 1)

    def test_report_mode_outside_git_sees_and_names_each_edit(self):
        # The user report "ct-watch does not work outside a Git repository": report mode, no .git anywhere above.
        shutil.rmtree(self.root / '.git', onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
        self.assertNotEqual(subprocess.run(['git', '-C', str(self.root), 'rev-parse', '--git-dir'],
                                           capture_output=True).returncode, 0)
        watch = Watch(self, self.root, run=False)
        self.assertIn('every 0.2 s', watch.stderr())
        edit(self.root / 'src/a.js', 'edited\n')
        first = watch.wait_lines(1, timeout=90)[0]
        self.assertEqual((first['outcome'], first['trigger']['paths']), ('reported', ['src/a.js']), watch.stderr())
        self.assertIs(first['trigger']['product_changed'], True)
        edit(self.root / 'src/b.js', 'edited\n')
        second = watch.wait_lines(2, timeout=90)[1]
        self.assertEqual((second['cycle'], second['trigger']['paths']), (2, ['src/b.js']))
        no_further_cycle(watch, 2)

    def test_symlinked_lock_or_folder_is_refused_and_never_written_through(self):
        # sweep N36: the lock was opened with open(..., 'a+') and truncated, through a symlink, in report mode too.
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        victim = Path(outside.name) / 'victim.txt'
        folder = self.root / '.clickthrough/runs/watch'
        for name in ('watch.lock', 'folder'):
            with self.subTest(name=name):
                victim.write_text('keep me\n')
                shutil.rmtree(folder, ignore_errors=True)
                if folder.is_symlink():
                    folder.unlink()
                if name == 'folder':
                    (Path(outside.name) / 'watch').mkdir(exist_ok=True)
                    folder.parent.mkdir(parents=True, exist_ok=True)
                    folder.symlink_to(Path(outside.name) / 'watch')
                    victim = Path(outside.name) / 'watch/watch.lock'
                    victim.write_text('keep me\n')
                else:
                    folder.mkdir(parents=True)
                    (folder / 'watch.lock').symlink_to(victim)
                out = tool(self.root, 'ct-watch.py', '--project', str(self.root), '--now', '--once')
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn('symlink', out.stderr)
                self.assertEqual(victim.read_text(), 'keep me\n')
                self.assertEqual(out.stdout, '')

    def test_watch_folder_swapped_for_a_symlink_later_is_never_written_through(self):
        # sweep N36: the folder was checked only at the start (and before a batch); status.json was then written
        # by atomic_json through a runs/watch swapped for a symlink, in report and run mode.
        for run in (False, True):
            with self.subTest(run=run):
                outside = tempfile.TemporaryDirectory()
                self.addCleanup(outside.cleanup)
                folder = self.root / '.clickthrough/runs/watch'
                for old in self.root.glob('.clickthrough/runs/watch.old*'):
                    shutil.rmtree(old)
                if folder.is_symlink():
                    folder.unlink()
                watch = Watch(self, self.root, run=run)
                folder.rename(self.root / f'.clickthrough/runs/watch.old{int(run)}')
                folder.symlink_to(outside.name)
                edit(self.root / 'src/a.js', f'edited {run}\n')
                watch.process.wait(timeout=scaled(90))
                self.assertEqual(watch.process.returncode, 2, watch.stderr())
                self.assertIn('status.json not written', watch.stderr())
                self.assertNotIn('Traceback', watch.stderr())
                self.assertEqual(os.listdir(outside.name), [])
                self.assertEqual(self.runs(), [])

    def test_second_watcher_is_refused_naming_the_first(self):
        watch = Watch(self, self.root, run=False)
        out = tool(self.root, 'ct-watch.py', '--project', str(self.root))
        self.assertEqual(out.returncode, 2)
        self.assertIn(f'another ct-watch is running on this project (pid {watch.process.pid})', out.stderr)

    def test_hand_started_batch_names_the_running_watcher(self):
        watch = Watch(self, self.root, run=False)
        out = tool(self.root, 'ct-parallel.py', '--all', '--new-run', '--target', 'local', '--environment', 'fixture',
                   '--', *command())
        self.assertEqual(json.loads(out.stdout)['watch_running'], {'pid': watch.process.pid})
        self.assertIn(f'ct-watch.py is running on this project (pid {watch.process.pid})', out.stderr)


class UsageTest(ProjectCase):
    def test_refusals_exit_2_before_any_run(self):
        cases = {
            'the command must contain {flow_id} or {test_file}': ['--update', '--environment', 'e', '--', 'true'],
            '--update needs a test command': ['--update'],
            'run mode needs --environment': ['--update', '--', *command()],
            'run mode records results in flows.yaml; pass --update': ['--environment', 'e', '--', *command()],
        }
        for message, args in cases.items():
            with self.subTest(message=message):
                out = tool(self.root, 'ct-watch.py', '--project', str(self.root), '--now', '--once', *args)
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn(message, out.stderr)
                self.assertEqual(self.runs(), [])


class RunModeTest(ProjectCase):
    def test_each_cycle_runs_only_the_affected_flow_in_its_own_run(self):
        run_all_by_hand(self.root)
        current = (self.root / '.clickthrough/runs/CURRENT').read_bytes()
        watch = Watch(self, self.root)
        expected = []
        for number, (name, flow) in enumerate((('a', 'FA'), ('b', 'FB'), ('a', 'FA')), start=1):
            edit(self.root / f'src/{name}.js', f'edit {number}\n')
            record = watch.wait_lines(number, f'cycle {number}')[-1]
            expected.append(flow)
            self.assertEqual(record['cycle'], number)
            # The batch's own registry write made no cycle of its own: this one was started by the edit.
            self.assertEqual(record['trigger']['paths'], [f'src/{name}.js'])
            self.assertEqual(record['outcome'], 'completed', watch.stderr())
            self.assertEqual(record['selection']['verdict'], 'SELECTED')
            self.assertEqual([f['id'] for f in record['batch']['flows']], [flow])
            self.assertEqual(record['batch']['flows'][0]['outcome'], 'pass')
            result = record['batch']['flows'][0]['result']
            self.assertTrue(result.startswith(f".clickthrough/runs/{record['run_id']}/"), result)
            self.assertNotIn('READY', json.dumps(without_copied_verdicts(record)))
        self.assertEqual(len({line['run_id'] for line in watch.lines()}), 3)
        self.assertEqual((self.root / '.clickthrough/runs/CURRENT').read_bytes(), current)
        # The last batch's own registry write starts no cycle either.
        no_further_cycle(watch, 3)

    def test_merge_in_progress_waits_then_runs(self):
        run_all_by_hand(self.root)
        marker = self.root / '.git/MERGE_HEAD'
        marker.write_text('0' * 40 + '\n')
        watch = Watch(self, self.root)
        edit(self.root / 'src/a.js', 'edited\n')
        first = watch.wait_lines(1)[0]
        self.assertEqual((first['outcome'], first['git_operation']), ('waiting_git_operation', 'MERGE_HEAD'))
        self.assertNotIn('batch', first)
        marker.unlink()
        second = watch.wait_lines(2)[1]
        self.assertEqual(second['outcome'], 'completed')
        self.assertEqual([f['id'] for f in second['batch']['flows']], ['FA'])

    def test_busy_stack_is_reported_once_then_retried(self):
        folder = self.root / '.clickthrough/runs/env'
        folder.mkdir(parents=True)
        lock = (folder / 'local.lock').open('a')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)    # as ct-env up, seed, reset or down hold it
        watch = Watch(self, self.root, '--now')
        first = watch.wait_lines(1)[0]
        self.assertEqual(first['outcome'], 'stack_busy')
        self.assertIn('is changing the local stack', first['error'])
        self.assertIsNone(first['run_id'])     # the run made for the refused batch is not left behind
        self.assertEqual(self.runs(), [])
        fcntl.flock(lock, fcntl.LOCK_UN)
        second = watch.wait_lines(2)[1]
        self.assertEqual((second['cycle'], second['outcome']), (2, 'completed'))
        self.assertEqual(len(self.runs()), 1)

    def test_test_writing_into_the_project_does_not_loop(self):
        watch = Watch(self, self.root, '--now', '--max-cycles', '5', '--change-interval', '60',
                      env={'CT_FIXTURE_WRITE': '1'})
        first, second = watch.wait_lines(2)[:2]
        self.assertEqual(first['outcome'], 'completed')
        self.assertEqual({flow['outcome'] for flow in first['batch']['flows']}, {'error'})
        self.assertIn('changed during execution', json.dumps(first['batch']['flows']))
        self.assertEqual(second['outcome'], 'changed_by_batch')
        self.assertEqual(second['paths'], ['out.txt'])
        self.assertIn('CT_EVIDENCE_DIR', second['advice'])
        # An edit elsewhere is tested again (and the test writes again: no further batch after it).
        edit(self.root / 'src/b.js', 'edited\n')
        third, fourth = watch.wait_lines(4)[2:4]
        self.assertEqual(third['outcome'], 'completed')
        self.assertEqual(fourth['outcome'], 'changed_by_batch')
        self.assertEqual(sum(1 for line in watch.lines() if 'batch' in line), 2)

    def test_saving_an_untested_file_again_tests_it(self):
        # sweep N44: the advice says "save again to test", but a save with the same content was absorbed.
        watch = Watch(self, self.root, '--now', '--max-cycles', '5', '--change-interval', '60',
                      env={'CT_FIXTURE_WRITE': '1'})
        second = watch.wait_lines(2)[1]
        self.assertEqual(second['outcome'], 'changed_by_batch')
        no_further_cycle(watch, 2)
        out = self.root / 'out.txt'
        same, later = out.read_text(), time.time() + 5
        out.write_text(same)
        os.utime(out, (later, later))
        third = watch.wait_lines(3)[2]
        self.assertEqual(third['outcome'], 'completed', watch.stderr())
        self.assertEqual(third['trigger']['paths'], ['out.txt'])
        self.assertIs(third['trigger']['product_changed'], True)
        self.assertIn('even unchanged', second['advice'])

    def test_saving_an_untested_file_again_tests_it_outside_git(self):
        shutil.rmtree(self.root / '.git', onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
        watch = Watch(self, self.root, '--now', '--max-cycles', '5', '--change-interval', '60',
                      env={'CT_FIXTURE_WRITE': '1'})
        second = watch.wait_lines(2, timeout=90)[1]
        self.assertEqual(second['outcome'], 'changed_by_batch', watch.stderr())
        no_further_cycle(watch, 2)
        out = self.root / 'out.txt'
        same, later = out.read_text(), time.time() + 5
        out.write_text(same)
        os.utime(out, (later, later))
        third = watch.wait_lines(3, timeout=90)[2]
        self.assertEqual((third['outcome'], third['trigger']['paths']), ('completed', ['out.txt']), watch.stderr())

    def test_symlinked_batch_output_is_refused_and_never_written_through(self):
        # sweep N36: batch.out and batch.err were opened with open(..., 'w') through a symlink.
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        folder = self.root / '.clickthrough/runs/watch'
        folder.mkdir(parents=True)
        for name in ('batch.out', 'batch.err'):
            with self.subTest(name=name):
                victim = Path(outside.name) / (name + '.victim')
                victim.write_text('keep me\n')
                for other in ('batch.out', 'batch.err'):
                    if (folder / other).is_symlink() or (folder / other).exists():
                        (folder / other).unlink()
                (folder / name).symlink_to(victim)
                out = tool(self.root, 'ct-watch.py', '--project', str(self.root), '--now', '--once', '--update',
                           '--environment', 'fixture', '--', *command())
                self.assertEqual(out.returncode, 2, out.stderr)
                record = json.loads(out.stdout)
                self.assertEqual(record['outcome'], 'error')
                self.assertIn('symlink', record['error'])
                self.assertEqual(victim.read_text(), 'keep me\n')
                self.assertEqual(self.runs(), [])

    def test_hard_linked_batch_output_is_refused_and_never_truncated(self):
        # sweep N36: O_NOFOLLOW does not see a hard link; batch.err linked to a file elsewhere was truncated.
        outside = tempfile.TemporaryDirectory(dir=self.root.parent)
        self.addCleanup(outside.cleanup)
        folder = self.root / '.clickthrough/runs/watch'
        folder.mkdir(parents=True)
        victim = Path(outside.name) / 'victim.txt'
        victim.write_text('keep me\n')
        os.link(victim, folder / 'batch.err')
        out = tool(self.root, 'ct-watch.py', '--project', str(self.root), '--now', '--once', '--update',
                   '--environment', 'fixture', '--', *command())
        self.assertEqual(out.returncode, 2, out.stderr)
        record = json.loads(out.stdout)
        self.assertEqual(record['outcome'], 'error')
        self.assertIn('hard link', record['error'])
        self.assertEqual(victim.read_text(), 'keep me\n')
        self.assertEqual(self.runs(), [])

    def test_invalid_yaml_with_select_all_is_an_error_cycle(self):
        # sweep N46: yaml.YAMLError from read_registry escaped run_cycle and killed the watcher with exit 1.
        registry = self.root / '.clickthrough/flows.yaml'
        registry.write_text(registry.read_text() + 'flows: [unclosed\n')
        out = tool(self.root, 'ct-watch.py', '--project', str(self.root), '--now', '--once', '--select', 'all',
                   '--update', '--environment', 'fixture', '--', *command())
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertNotIn('Traceback', out.stderr)
        record = json.loads(out.stdout)
        self.assertEqual(record['outcome'], 'error')
        self.assertIn('flows.yaml is not valid YAML', record['error'])
        self.assertEqual(self.runs(), [])

    def test_a_tree_that_cannot_be_read_is_an_error_cycle(self):
        # sweep N45: an OSError from exact_state (a file vanishing under it, every attempt) killed ct-watch with
        # exit 1, the code of "a flow failed".
        watch = load_watch()
        args = argparse_namespace(max_cycles=1)
        watcher = watch.Watcher(args, self.root, [])
        real = watch.ct_changes.exact_state
        calls = []

        def failing(root):
            calls.append(root)
            if len(calls) == 1:
                return real(root)
            raise FileNotFoundError(2, 'No such file or directory', 'src/vanished.js')
        with mock.patch.object(watch.ct_changes, 'exact_state', failing), \
                mock.patch.object(watch.ct_changes, 'quick_scan', side_effect=[{'head': 'x', 'entries': {}},
                                                                               {'head': 'y', 'entries': {}}]), \
                mock.patch.object(watch, 'settle', lambda root, scan, interval, quiet: scan), \
                mock.patch.object(watch.time, 'sleep'), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
            self.assertEqual(watcher.loop(), 2)
        record = json.loads((self.root / '.clickthrough/runs/watch/status.json').read_text())
        self.assertEqual(record['outcome'], 'error')
        self.assertIn('vanished.js', record['error'])

    def test_test_writing_into_the_project_does_not_loop_outside_git(self):
        shutil.rmtree(self.root / '.git', onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
        watch = Watch(self, self.root, '--now', '--max-cycles', '5', '--change-interval', '60',
                      env={'CT_FIXTURE_WRITE': '1'})
        first, second = watch.wait_lines(2, timeout=90)[:2]
        self.assertEqual({flow['outcome'] for flow in first['batch']['flows']}, {'error'})
        self.assertEqual(second['outcome'], 'changed_by_batch', watch.stderr())
        self.assertEqual(second['paths'], ['out.txt'])
        # An edit is still seen and tested, and named.
        edit(self.root / 'src/b.js', 'edited\n')
        third, fourth = watch.wait_lines(4, timeout=90)[2:4]
        self.assertEqual((third['outcome'], third['trigger']['paths']), ('completed', ['src/b.js']))
        self.assertEqual(fourth['outcome'], 'changed_by_batch')
        no_further_cycle(watch, 4)

    def test_test_writing_into_the_project_does_not_loop_when_it_supersedes_its_batch(self):
        # The default --change-interval (2 s) and a test that writes out.txt, then keeps running past it:
        # ct-parallel stops the batch itself. That cannot be told apart from an edit made while the batch ran,
        # so one more batch runs; when the same file changes under it too, the watcher stops starting batches.
        watch = Watch(self, self.root, '--now', '--max-cycles', '5',
                      env={'CT_FIXTURE_WRITE': 'first', 'CT_FIXTURE_SLEEP': '8'})
        lines = watch.wait_lines(3, timeout=90)
        self.assertEqual([line['outcome'] for line in lines[:3]], ['superseded', 'superseded', 'changed_by_batch'],
                         watch.stderr())
        self.assertEqual(lines[0]['batch']['superseded_by']['paths'], ['out.txt'])
        self.assertEqual(lines[1]['trigger']['paths'], ['out.txt'])
        self.assertEqual(lines[2]['paths'], ['out.txt'])
        self.assertIn('CT_EVIDENCE_DIR', lines[2]['advice'])
        no_further_cycle(watch, 3)
        self.assertEqual(sum(1 for line in watch.lines() if 'batch' in line), 2)

    def test_nothing_tested_for_the_last_change_is_not_exit_0(self):
        # The only batch ran nothing successfully, and the change after it is not tested.
        watch = Watch(self, self.root, '--now', '--max-cycles', '2', '--change-interval', '60',
                      env={'CT_FIXTURE_WRITE': '1'})
        self.assertEqual(watch.process.wait(timeout=scaled(90)), 2, watch.stderr())
        first, second = watch.lines()
        self.assertEqual({flow['outcome'] for flow in first['batch']['flows']}, {'error'})
        self.assertEqual(second['outcome'], 'changed_by_batch')
        gate = json.loads(tool(self.root, 'ct-check.py', '--json').stdout)
        self.assertEqual(second['gate']['verdict'], gate['verdict'])

    def test_sigterm_during_a_batch_stops_everything(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        hold = Path(outside.name) / 'hold'
        hold.write_text('x')
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp), flows=('HOLDA',))
            watch = Watch(self, root, '--now', env={'CT_FIXTURE_HOLD': str(hold)})
            pid = wait_for(lambda: read_ints(root / 'clickthrough-tests/.results/state/HOLDA.pid'),
                           'the HOLD flow to start')[0]
            status = json.loads((root / '.clickthrough/runs/watch/status.json').read_text())
            self.assertEqual(status['outcome'], 'running')
            self.assertEqual(status['batch']['flows'], ['HOLDA'])
            self.assertTrue(status['batch']['run_id'] and status['batch']['pid'])
            began = time.monotonic()
            watch.process.send_signal(signal.SIGTERM)
            self.assertEqual(watch.process.wait(timeout=scaled(30)), 130)
            self.assertLess(time.monotonic() - began, scaled(30))
            wait_for(lambda: not group_alive(pid), "the test's process group to end")
            last = watch.lines()[-1]
            self.assertEqual(last['outcome'], 'stopped')
            self.assertIs(last['batch']['interrupted'], True)
            self.assertEqual(json.loads((root / '.clickthrough/runs/watch/status.json').read_text()), last)
            self.assertNotIn('HOLDA', receipts(root))


class ReadyGateTest(unittest.TestCase):
    def test_ready_appears_only_inside_the_copied_gate_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            test_ct_affected_gate.GateGuaranteeTest('ready_project').ready_project(root)
            out = tool(root, 'ct-watch.py', '--project', str(root), '--now', '--once', '--select', 'all',
                       '--update', '--environment', 'local fixture', '--', *command())
            self.assertEqual(out.returncode, 0, out.stderr)
            record = json.loads(out.stdout)
            self.assertEqual(record['outcome'], 'completed')
            self.assertEqual(record['gate']['verdict'], 'READY', record['gate'])
            self.assertIn('READY', record['batch']['change_check']['statement'])
            self.assertNotIn('READY', json.dumps(without_copied_verdicts(record)))
            self.assertNotIn('READY', out.stderr.replace('gate: READY', ''))


class VerdictTextTest(unittest.TestCase):
    def test_ready_appears_only_where_the_gate_said_it(self):
        module = load_watch()
        for verdict in ('READY', 'CANNOT TELL (fix the errors above first)'):
            with self.subTest(verdict=verdict):
                watcher = module.Watcher(type('Args', (), {})(), Path('.'), ['x'])
                gate = {'verdict': verdict, 'errors': [], 'exit_code': 0}
                batch = {'gate': gate, 'change_check': {'statement': 'The release gate says READY.'}}
                record = watcher.record('t', {'paths': []}, 'completed', batch=batch, gate=gate)
                self.assertNotIn('READY', json.dumps(without_copied_verdicts(record)))
                self.assertEqual(record['gate']['verdict'], verdict)
        self.assertNotIn('READY', module.NOTE + module.BATCH_ADVICE)


if __name__ == '__main__':
    unittest.main()
