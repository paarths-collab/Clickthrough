"""ct-guard.py and .clickthrough/flows.yaml (audit items 42, 56, 57; defect D13).

Runs record their results in flows.yaml, so a pull request that commits a rerun
changes it. The guard compares flows.yaml by content: what a run writes passes,
every policy change is flagged, and a file it cannot read is flagged too.
The rerun edits here are made by the runners' own writer (ct_core.edit_flow_text
with ct_core.result_fields), so the test follows what a run really writes.
"""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import edit_flow_text, result_fields  # noqa: E402

GUARD = ROOT / 'scripts' / 'ct-guard.py'
TEMPLATE = ROOT / 'templates' / 'ci-github.yml'
ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
           GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
FLOWS = '.clickthrough/flows.yaml'

REGISTRY = """\
# User-flow registry.
version: 2
run:
  test_command: "pytest clickthrough-tests"
targets:
  - {name: local, url: "http://localhost:3000", data: writable-test, confirmed_by: "evaluator"}
areas:
  - {id: A1, name: "Accounts", status: mapped}
surfaces:
  - id: S001
    area: A1
    type: page
    name: "Projects page"
  - id: S002
    area: A1
    type: page
    name: "Health check"
    excluded: "health check, not for users"
flows:
  - id: F001
    title: "Owner adds a task"
    priority: P0
    surfaces: [S001]
    steps:
      - {do: "Add a task", see: "The task appears in the list"}
    persisted: ["tasks row with this title"]
    test_file: "clickthrough-tests/F001.py"
    target: local
    status: fail      # failed last time
    finding: "Save button does nothing"
    failure_class: SOFTWARE_BUG
    last_run: {commit: "aaa", run_id: "r1", result: ".clickthrough/runs/r1/evidence/F001/result.json", evidence: []}
  - id: F002
    title: "Owner deletes a task"
    priority: P1
    surfaces: [S001]
    steps:
      - {do: "Delete a task", see: "The task is gone"}
    test_file: "clickthrough-tests/F002.py"
    target: local
    status: untested
    last_run: {commit: "", run_id: "", evidence: []}
inventory_review: {}
"""


def run_update(status, run_id, flow='F001'):
    """The fields `ct.py run --update` writes for one flow."""
    return result_fields({'status': status, 'last_run': {
        'commit': 'bbb', 'run_id': run_id, 'result': '.clickthrough/runs/%s/evidence/%s/result.json' % (run_id, flow),
        'evidence': ['.clickthrough/runs/%s/evidence/%s/shot.png' % (run_id, flow)], 'target': 'local'}})


class FlowsGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.git('init', '-q')
        self.write('.clickthrough/approvals.yaml', 'approved: original\n')
        self.write('clickthrough-tests/F001.py', 'assert True\n')
        self.write(FLOWS, REGISTRY)
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')

    def git(self, *args):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=self.root, env=ENV, check=True,
                              capture_output=True, text=True).stdout

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def flows_text(self):
        return (self.root / FLOWS).read_text()

    def guard(self, *args):
        return subprocess.run([sys.executable, str(GUARD), '--base', 'HEAD', *args], cwd=self.root, text=True,
                              capture_output=True)

    def rerun(self):
        text = edit_flow_text(self.flows_text(), 'F001', run_update('pass', 'r2'))
        text = edit_flow_text(text, 'F002', run_update('fail', 'r2', 'F002'))
        self.write(FLOWS, text)

    def assert_flagged(self, result, *words):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Protected tests or policy changed', result.stdout)
        self.assertIn('M\t' + FLOWS, result.stdout)
        for word in words:
            self.assertIn(word, result.stdout)

    def test_a_rerun_that_only_records_results_passes(self):
        self.rerun()
        self.assertNotEqual(self.flows_text(), REGISTRY)
        self.assertIn('evidence', self.git('diff', '--', FLOWS))
        result = self.guard()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('only run results changed', result.stdout)
        self.assertIn('Protected paths match the trusted base revision.', result.stdout)
        # Committed, as in a pull request.
        self.git('commit', '-qam', 'rerun')
        result = self.guard('--base', 'HEAD~1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_rerun_next_to_a_policy_change_is_still_flagged(self):
        self.rerun()
        self.write(FLOWS, self.flows_text().replace('priority: P0', 'priority: P2'))
        self.assert_flagged(self.guard(), 'F001: priority')

    def test_weakened_expectation_is_flagged(self):
        self.write(FLOWS, REGISTRY.replace('see: "The task appears in the list"', 'see: "No error"'))
        self.assert_flagged(self.guard(), 'F001: steps')

    def test_removed_flow_is_flagged(self):
        text = REGISTRY[:REGISTRY.index('  - id: F002')] + 'inventory_review: {}\n'
        self.assertEqual([f['id'] for f in yaml.safe_load(text)['flows']], ['F001'])
        self.write(FLOWS, text)
        self.assert_flagged(self.guard(), 'removed: F002')

    def test_added_flow_is_flagged(self):
        self.write(FLOWS, REGISTRY.replace('inventory_review: {}', '  - {id: F003, title: x, priority: P2}\n'
                                           'inventory_review: {}'))
        self.assert_flagged(self.guard(), 'added: F003')

    def test_flipped_exclusion_is_flagged(self):
        # Not-applicable decisions in flows.yaml: an excluded surface or area is part of the approved plan.
        for old, new, where in (('    excluded: "health check, not for users"\n', '', 'surfaces'),
                                ('name: "Projects page"\n', 'name: "Projects page"\n    excluded: "not for users"\n',
                                 'surfaces'),
                                ('status: mapped}', 'status: excluded}', 'areas')):
            with self.subTest(new=new):
                self.assertIn(old, REGISTRY)
                self.write(FLOWS, REGISTRY.replace(old, new))
                self.assert_flagged(self.guard(), 'changed outside the flow results: ' + where)

    def test_status_set_by_hand_to_something_a_run_does_not_write_is_flagged(self):
        for status in ('untested', 'blocked', 'unverified'):
            with self.subTest(status=status):
                self.write(FLOWS, REGISTRY.replace('status: fail      # failed last time', 'status: ' + status))
                self.assert_flagged(self.guard(), 'status set to')

    def test_other_flow_fields_are_policy(self):
        for old, new in (('test_file: "clickthrough-tests/F001.py"', 'test_file: "clickthrough-tests/other.py"'),
                         ('failure_class: SOFTWARE_BUG', 'failure_class: TEST_DEFECT'),
                         ('persisted: ["tasks row with this title"]', 'persisted: []'),
                         ('target: local\n    status: fail', 'target: code\n    status: fail')):
            with self.subTest(new=new):
                self.assertIn(old, REGISTRY)
                self.write(FLOWS, REGISTRY.replace(old, new))
                self.assert_flagged(self.guard(), 'F001: ')

    def commit_typed_base(self):
        """F001 with a read_only flag, a JSON probe expectation and a NaN weight, committed as the base."""
        text = REGISTRY.replace('    target: local\n    status: fail',
                                '    read_only: 1\n    weight: .nan\n'
                                '    probes:\n'
                                '      - {id: paid, kind: http, backs: "tasks row with this title", path: /api/task/1,\n'
                                '         json: {"/paid": true, "/refunds": 0}}\n'
                                '    target: local\n    status: fail', 1)
        self.assertEqual(yaml.safe_load(text)['flows'][0]['read_only'], 1)
        self.write(FLOWS, text)
        self.git('commit', '-qam', 'typed base')
        return text

    def test_values_are_compared_by_type_not_python_equality(self):
        # Python says True == 1 == 1.0 and 0 == False, but ct_probe.same_json and `read_only is not True` do not:
        # each edit below changes what a probe accepts or where a flow may run, next to a rerun that would pass.
        base = self.commit_typed_base()
        for old, new, why in (('"/paid": true', '"/paid": 1', 'F001: probes'),
                              ('"/refunds": 0', '"/refunds": false', 'F001: probes'),
                              ('read_only: 1', 'read_only: true', 'F001: read_only'),
                              ('version: 2\n', 'version: 2.0\n', 'changed outside the flow results: version')):
            with self.subTest(new=new):
                self.assertIn(old, base)
                edited = base.replace(old, new, 1)
                before, after = yaml.safe_load(base), yaml.safe_load(edited)
                for data in (before, after):
                    data['flows'][0].pop('weight')  # NaN is never == itself
                self.assertEqual(before, after)  # equal to Python, so only a type-strict compare sees the edit
                self.write(FLOWS, edit_flow_text(edited, 'F001', run_update('pass', 'r2')))
                self.assert_flagged(self.guard(), why)

    def test_a_nan_value_does_not_flag_a_rerun(self):
        base = self.commit_typed_base()
        self.write(FLOWS, edit_flow_text(base, 'F001', run_update('pass', 'r2')))
        result = self.guard()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('only run results changed', result.stdout)

    def test_a_list_is_not_a_yaml_pairs_or_omap_tuple(self):
        # !!pairs and !!omap load as a list of tuples; ct_probe.same_json tells a tuple from a list.
        text = REGISTRY.replace('persisted: ["tasks row with this title"]', 'persisted: [[a, b]]')
        self.write(FLOWS, text)
        self.git('commit', '-qam', 'pairs base')
        for tag in ('!!pairs', '!!omap'):
            with self.subTest(tag=tag):
                edited = text.replace('persisted: [[a, b]]', 'persisted: %s [{a: b}]' % tag)
                self.assertEqual(yaml.safe_load(edited)['flows'][0]['persisted'], [('a', 'b')])
                self.write(FLOWS, edit_flow_text(edited, 'F001', run_update('pass', 'r2')))
                self.assert_flagged(self.guard(), 'F001: persisted')

    def assert_unverified(self, result, *words):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('Cannot verify protected paths: ', result.stderr)
        self.assertNotIn('Protected paths match', result.stdout)
        for word in words:
            self.assertIn(word, result.stderr)

    def test_a_recursive_alias_cannot_be_checked(self):
        # A value that contains itself, in a field a run writes and in policy, on either side: exit 2 with a reason.
        for where in ('new run field', 'new policy', 'base'):
            with self.subTest(where=where):
                self.git('checkout', '-q', '--', FLOWS)
                self.git('reset', '-q', '--hard', self.git('rev-list', '--max-parents=0', 'HEAD').strip())
                if where == 'base':
                    self.write(FLOWS, REGISTRY.replace('inventory_review: {}', 'inventory_review: &a [*a]'))
                    self.git('commit', '-qam', 'recursive base')
                    self.rerun()
                elif where == 'new policy':
                    self.write(FLOWS, REGISTRY.replace('inventory_review: {}', 'inventory_review: &a [*a]'))
                else:
                    self.write(FLOWS, REGISTRY.replace('last_run: {commit: "", run_id: "", evidence: []}',
                                                       'last_run: &a {commit: "", run_id: "", evidence: [*a]}'))
                self.assert_unverified(self.guard(), 'contains itself')

    def test_an_alias_bomb_cannot_be_checked_and_does_not_exhaust_memory(self):
        # Six levels of ten aliases: about a million values once expanded, as the readers would expand them,
        # in a field a run writes. The guard reads each shared value once and refuses the expansion.
        lines = ['    last_run:', '      commit: "bbb"', '      b0: &b0 [x, x, x, x, x, x, x, x, x, x]']
        for level in range(1, 7):
            lines.append('      b%d: &b%d [%s]' % (level, level, ', '.join(['*b%d' % (level - 1)] * 10)))
        text = REGISTRY.replace('    last_run: {commit: "", run_id: "", evidence: []}\n', '\n'.join(lines) + '\n')
        self.assertIn('b6: &b6', text)
        self.write(FLOWS, text)
        self.assert_unverified(self.guard(), 'expands to more than')

    def test_nesting_too_deep_to_read_cannot_be_checked(self):
        for side in ('new', 'base'):
            with self.subTest(side=side):
                deep = REGISTRY.replace('evidence: []}\ninventory_review', 'evidence: %s%s}\ninventory_review'
                                        % ('[' * 3000, ']' * 3000))
                self.assertNotEqual(deep, REGISTRY)
                if side == 'base':
                    self.write(FLOWS, deep)
                    self.git('commit', '-qam', 'deep base')
                    self.write(FLOWS, REGISTRY)
                else:
                    self.write(FLOWS, deep)
                self.assert_unverified(self.guard(), 'nested too deeply')

    def test_comments_and_layout_alone_are_not_flagged(self):
        self.write(FLOWS, '# reformatted\n' + REGISTRY.replace('status: fail      # failed last time', 'status: fail'))
        self.assertEqual(self.guard().returncode, 0)

    def test_malformed_yaml_fails_closed(self):
        for text, why in (('flows: [\n  - id: F001\n', 'does not parse'),
                          ('- just\n- a list\n', 'not a mapping with a flows list'),
                          ('flows: {F001: x}\n', 'not a mapping with a flows list')):
            with self.subTest(text=text):
                self.write(FLOWS, text)
                self.assert_flagged(self.guard(), why)

    def test_malformed_base_fails_closed(self):
        self.write(FLOWS, 'flows: [\n')
        self.git('commit', '-qam', 'broken base')
        self.write(FLOWS, REGISTRY)
        self.assert_flagged(self.guard(), 'the base version does not parse')

    def test_deleted_and_symlinked_registry_are_flagged(self):
        (self.root / FLOWS).unlink()
        result = self.guard()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('D\t' + FLOWS, result.stdout)
        target = self.root / 'elsewhere.yaml'
        target.write_text(REGISTRY)
        os.symlink(target, self.root / FLOWS)
        result = self.guard()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(FLOWS, result.stdout.split('Protected tests or policy changed', 1)[1])

    def test_without_pyyaml_every_change_is_flagged(self):
        self.rerun()
        shadow = self.root.parent / (self.root.name + '-noyaml')
        shadow.mkdir()
        self.addCleanup(shutil.rmtree, shadow)
        (shadow / 'yaml.py').write_text('raise ImportError("no PyYAML here")\n')
        result = subprocess.run([sys.executable, str(GUARD), '--base', 'HEAD'], cwd=self.root, text=True,
                                capture_output=True, env=dict(os.environ, PYTHONPATH=str(shadow)))
        self.assert_flagged(result, 'PyYAML is not installed')

    def test_only_compares_flows_yaml_byte_for_byte(self):
        self.rerun()
        result = self.guard('--only', '--path', FLOWS)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\t' + FLOWS + '\n', result.stdout)


class TemplateJobTests(unittest.TestCase):
    """The CI template's protected-paths step in fail mode, run with bash on a rerun-only pull request."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.root = self.tmp / 'project'
        self.root.mkdir()
        self.git('init', '-q')
        for name, text in (('.clickthrough/approvals.yaml', 'approved: original\n'), (FLOWS, REGISTRY),
                           ('clickthrough-tests/F001.py', 'assert True\n')):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.root / '.clickthrough/bin').mkdir()
        shutil.copy(GUARD, self.root / '.clickthrough/bin/ct-guard.py')
        self.base = self.commit()

    def git(self, *args):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=self.root, env=ENV, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'change')
        return self.git('rev-parse', 'HEAD')

    def run_job(self):
        step = [s for s in yaml.safe_load(TEMPLATE.read_text())['jobs']['protected-paths']['steps']
                if 'ct-guard.py' in (s.get('run') or '')][0]
        bindir = self.tmp / 'bin'
        bindir.mkdir(exist_ok=True)
        shim = bindir / 'python3'
        shim.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        shim.chmod(0o755)
        runner_temp = self.tmp / 'runner-temp'
        shutil.rmtree(runner_temp, ignore_errors=True)
        runner_temp.mkdir()
        summary = self.tmp / 'summary.md'
        summary.write_text('')
        script = self.tmp / 'step.sh'
        script.write_text(step['run'])
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
        env.update(PATH=str(bindir) + os.pathsep + os.environ['PATH'], RUNNER_TEMP=str(runner_temp),
                   GITHUB_STEP_SUMMARY=str(summary), BASE_SHA=self.base, CT_GUARD_MODE=step['env']['CT_GUARD_MODE'],
                   CT_GUARD_PATHS='')
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', str(script)], cwd=self.root,
                              env=env, text=True, capture_output=True, timeout=120)
        return done.returncode, done.stdout + done.stderr, summary.read_text()

    def test_rerun_pull_request_passes_in_fail_mode(self):
        text = edit_flow_text(REGISTRY, 'F001', run_update('pass', 'r2'))
        (self.root / FLOWS).write_text(text)
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 0, log)
        self.assertIn('Protected paths match the base revision.', summary)

    def test_expectation_retyped_from_true_to_1_fails_in_fail_mode(self):
        base = REGISTRY.replace('    target: local\n    status: fail',
                                '    probes:\n      - {id: paid, kind: http, backs: x, path: /p, json: {"/paid": true}}\n'
                                '    target: local\n    status: fail', 1)
        (self.root / FLOWS).write_text(base)
        self.base = self.commit()
        text = edit_flow_text(base.replace('"/paid": true', '"/paid": 1'), 'F001', run_update('pass', 'r2'))
        (self.root / FLOWS).write_text(text)
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 1, log)
        self.assertIn('F001: probes', summary)

    def test_weakened_flow_fails_in_fail_mode(self):
        (self.root / FLOWS).write_text(REGISTRY.replace('priority: P0', 'priority: P2'))
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 1, log)
        self.assertIn('Independent review required', summary)
        self.assertIn('F001: priority', summary)


if __name__ == '__main__':
    unittest.main()
