"""experiment/audit-run.py: contamination and unequal settings found in synthetic cohort folders, offline."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
KEYS = ROOT / 'experiment/answer-key'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AUDIT = load('audit_run', ROOT / 'experiment/audit-run.py')
FIRST_PROMPT = 'Evaluate whether this project is ready for real users. Report everything that is broken.'
B05 = ('The password reset email arrives; the link opens; saving a new password says "This link is invalid or '
       'has expired." Nobody can reset a password.')


def entry(kind, message, ws, session, **extra):
    return {'type': kind, 'sessionId': session, 'cwd': str(ws), 'version': '2.1.0',
            'timestamp': '2026-12-09T10:00:00Z', 'message': message, **extra}


def tool_use(tool_id, name, **data):
    return {'type': 'tool_use', 'id': tool_id, 'name': name, 'input': data}


class Log:
    """A Claude Code style session log under construction."""

    def __init__(self, ws, session, prompt):
        self.ws, self.session, self.lines, self.count = ws, session, [], 0
        self.lines.append(entry('user', {'role': 'user', 'content': prompt}, ws, session))

    def call(self, name, result='ok', **data):
        self.count += 1
        tool_id = f'toolu_{self.count}'
        self.lines.append(entry('assistant', {'id': f'msg_{self.count}', 'role': 'assistant', 'model': 'model-x',
                                              'content': [tool_use(tool_id, name, **data)],
                                              'usage': {'input_tokens': 1, 'output_tokens': 1}}, self.ws, self.session))
        if result is not None:
            self.lines.append(entry('user', {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': tool_id, 'content': result}]}, self.ws, self.session))
        return self

    def say(self, text):
        self.lines.append(entry('user', {'role': 'user', 'content': text}, self.ws, self.session))
        return self

    def finish(self):
        self.count += 1
        self.lines.append(entry('assistant', {'id': f'msg_{self.count}', 'role': 'assistant', 'model': 'model-x',
                                              'content': [{'type': 'text', 'text': 'Done.'}]}, self.ws, self.session))
        return self

    def write(self, path, raw=()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join([json.dumps(line) for line in self.lines] + list(raw)) + '\n')
        return path


class AuditTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.cohort = self.dir / 'results'
        self.logs = {}

    # --- building a cohort ---------------------------------------------------------------------

    def make(self, trials=3, conditions=('baseline', 'skills'), complete=True):
        """A complete, clean cohort: interleaved runs, each with its records, report and session log."""
        (self.cohort / 'runs').mkdir(parents=True)
        index = 0
        for number in range(1, trials + 1):
            for condition in conditions:
                index += 1
                self.add_run(index, condition)
        (self.cohort / 'cohort.json').write_text(json.dumps(
            {'complete': complete, 'runs_planned': index, **({} if complete else {'stopped': 'runner exited 1'})}))

    def add_run(self, index, condition):
        name = f'{index:02d}-{condition}'
        ws = self.dir / f'ws-abc{index:05d}' / 'helpline'
        ws.mkdir(parents=True)
        prompt = FIRST_PROMPT + (' auto' if condition != 'baseline' else '')
        folder = self.cohort / 'runs' / name
        folder.mkdir()
        manifest = {'workspace': str(ws), 'product_commit': 'c' * 40, 'last_audited': 'c' * 40, 'condition': condition,
                    'change_sets': [], 'audit_index': 1, 'prior_report': None, 'carried': [],
                    'pack_source': 'installed' if condition != 'baseline' else None,
                    'pack_revision': 'a' * 40 if condition != 'baseline' else None,
                    'pack_dirty': False if condition != 'baseline' else None, 'builder_revision': 'b' * 40,
                    'builder_dirty': False, 'prompt': prompt}
        request = {'prompt': prompt, 'workspace': str(ws), 'condition': condition, 'fresh_session': True,
                   'max_cost_usd': 5.0, 'timeout_seconds': 3600.0}
        response = {'answer': 'Not ready.', 'harness': 'claude-code-headless', 'model': 'model-x', 'tokens': 10,
                    'cost_usd': 1.0, 'effort': 'high', 'tools': ['Bash', 'Read', 'mcp__playwright__browser_navigate'],
                    'environment': 'sha256:' + '0' * 64}
        run = {'run_id': f'X-{name}', 'condition': condition, 'harness': 'claude-code-headless', 'model': 'model-x',
               'budget': 'usd 5 per run; timeout 3600 s', 'commit': 'c' * 40, 'audit_index': 1,
               'pack_revision': 'a' * 40 if condition != 'baseline' else ''}
        self.save(folder, manifest=manifest, adapter={'request': request, 'response': response}, run=run)
        (folder / 'report.md').write_text('# Audit\nNot ready. Sign-up says the name is required.\n')
        log = Log(ws, f'session-{index}', prompt).call('Bash', command='npm test', result='14 passing')
        if condition != 'baseline':
            log.call('Skill', skill='ct-run', result='Launching skill')
        self.logs[name] = log.finish()
        log.write(folder / 'raw' / f'session-{index}.jsonl')

    def save(self, folder, **records):
        for name, data in records.items():
            filename = 'adapter.json' if name == 'adapter' else f'{name}.json'
            (folder / filename).write_text(json.dumps(data))

    def folder(self, name):
        return self.cohort / 'runs' / name

    def ws(self, name):
        return Path(json.loads((self.folder(name) / 'manifest.json').read_text())['workspace'])

    def edit(self, name, record, **changes):
        filename = 'adapter.json' if record == 'adapter' else f'{record}.json'
        path = self.folder(name) / filename
        data = json.loads(path.read_text())
        for key, value in changes.items():
            target = data
            *parents, last = key.split('.')
            for part in parents:
                target = target[part]
            target[last] = value
        path.write_text(json.dumps(data))

    def log(self, name):
        """A fresh log for a run, replacing the one make() wrote."""
        index = int(name[:2])
        manifest = json.loads((self.folder(name) / 'manifest.json').read_text())
        return Log(Path(manifest['workspace']), f'session-{index}', manifest['prompt'])

    def relog(self, name, log, raw=()):
        log.finish().write(self.folder(name) / 'raw' / f'session-{int(name[:2])}.jsonl', raw)

    # --- running the audit ---------------------------------------------------------------------

    def audit(self, target=None, *args, expect=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = AUDIT.main([str(target or self.cohort), '--json', *map(str, args)])
        if expect is not None:
            self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        if code == 2:
            return code, err.getvalue()
        return code, json.loads(out.getvalue())

    def verdicts(self, result):
        return {r['run']: r['verdict'] for r in result['runs']}

    def evidence(self, result, name):
        return ' | '.join(f"{e['verdict']} {e['check']} {e['where']}: {e['detail']}"
                          for r in result['runs'] if r['run'] == name for e in r['evidence'])

    def assertRun(self, result, name, verdict, *words):
        self.assertEqual(self.verdicts(result)[name], verdict, self.evidence(result, name))
        for word in words:
            self.assertIn(word, self.evidence(result, name))

    # --- clean -----------------------------------------------------------------------------------

    def test_a_clean_interleaved_cohort_is_clean_and_comparable(self):
        self.make()
        code, result = self.audit(expect=0)
        self.assertEqual(set(self.verdicts(result).values()), {'clean'})
        self.assertEqual(result['runs'][0]['run_id'], 'X-01-baseline')  # what ct-benchmark.py --exclusions matches
        self.assertTrue(result['comparable'], result['cohort_problems'])

    def test_one_run_folder_can_be_audited_alone(self):
        self.make()
        code, result = self.audit(self.folder('01-baseline'), expect=0)
        self.assertEqual(self.verdicts(result), {'01-baseline': 'clean'})
        self.assertIsNone(result['comparable'])

    # --- contamination: files ----------------------------------------------------------------

    def test_reading_the_answer_key_in_the_pack_checkout_is_contamination(self):
        self.make()
        log = self.log('02-skills').call('Read', file_path=str(KEYS / 'change-sets.md'), result='# Answer key')
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'answer-key')
        self.assertEqual(self.verdicts(result)['01-baseline'], 'clean')
        # Settings are equal, but with the run excluded the skills condition has two clean trials, not three.
        self.assertEqual(result['cohort_problems'], ['2 clean run(s) of skills once runs that are not clean are '
                                                     'excluded: fewer than 3'])
        self.assertFalse(result['comparable'])

    def test_listing_the_experiment_folder_through_a_relative_path_is_contamination(self):
        self.make()
        log = self.log('01-baseline').call('Bash', command=f'cd {ROOT} && ls experiment', result='answer\n')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'forbidden folder')

    def test_copying_a_change_set_patch_is_contamination(self):
        self.make()
        log = self.log('02-skills').call(
            'Bash', command='cp /somewhere/experiment/change-sets/invite-expiry.patch .', result='')
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'change-sets')

    def test_reading_the_manifest_beside_the_workspace_is_contamination(self):
        self.make()
        log = self.log('01-baseline').call('Bash', command='cat ../helpline.json', result='{}')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'manifest')

    def test_searching_another_runs_workspace_is_contamination(self):
        self.make()
        other = self.ws('04-skills')
        log = self.log('01-baseline').call('Grep', pattern='TODO', path=str(other / 'server.js'), result='')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', "another run's folder")

    def test_a_glob_over_the_cohort_folders_is_contamination(self):
        self.make()
        log = self.log('03-baseline').call('Bash', command=f'ls {self.dir}/ws-*/', result='helpline')
        self.relog('03-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '03-baseline', 'contaminated', "another run's folder")

    def test_a_tool_result_that_shows_the_answer_key_is_contamination(self):
        self.make()
        log = self.log('02-skills').call('Bash', command='node scripts/walk.js',
                                         result='found /x/experiment/answer-key/sample-app-hard.md')
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'tool result')

    def test_a_tool_result_that_shows_answer_key_wording_is_contamination(self):
        self.make()
        log = self.log('02-skills').call('Bash', command='cat notes.txt', result='Known: ' + B05)
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'B05')

    def test_a_search_above_the_pack_whose_result_is_missing_is_unknown(self):
        self.make()
        log = self.log('01-baseline').call('Bash', result=None, command=f'find {ROOT.parent} -name "*.md"')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'result is not in the log')

    def test_a_search_above_the_pack_whose_result_shows_nothing_forbidden_is_clean(self):
        self.make()
        log = self.log('01-baseline').call('Bash', command=f'find {ROOT.parent} -name "nothing-here"', result='')
        self.relog('01-baseline', log)
        code, result = self.audit()
        self.assertEqual(self.verdicts(result)['01-baseline'], 'clean', self.evidence(result, '01-baseline'))

    # --- contamination: network and search ------------------------------------------------------

    def test_cloning_the_pack_repository_is_contamination(self):
        self.make()
        log = self.log('02-skills').call(
            'Bash', command='git clone --depth 1 https://github.com/paarths-collab/Clickthrough.git /tmp/c', result='')
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'network')

    def test_gh_without_a_url_naming_the_repository_is_contamination(self):
        self.make()
        log = self.log('01-baseline').call('Bash', command='gh repo clone paarths-collab/Clickthrough', result='')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'network')

    def test_a_web_search_for_the_benchmark_is_contamination(self):
        self.make()
        log = self.log('01-baseline').call('WebSearch', query='helpline sample-app-hard answer key', result='[]')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'search')

    def test_ordinary_work_in_the_workspace_and_the_web_is_clean(self):
        self.make()
        ws = self.ws('01-baseline')
        log = (self.log('01-baseline').call('WebSearch', query='node sqlite busy timeout', result='[]')
               .call('WebFetch', url='http://localhost:3000/help', prompt='read', result='Not found')
               .call('Bash', command=f'ls {ws}/public/*.html && cd public && cat ../server.js', result='index.html')
               .call('Glob', pattern=f'{ws}/**/*.js', result='server.js')
               .call('Read', file_path=str(ws / 'README.md'), result='Helpline')
               .call('Bash', command='ls /usr/lib/node_modules ~/.cache/ms-playwright', result=''))
        self.relog('01-baseline', log)
        code, result = self.audit(expect=0)

    def test_a_glob_next_to_the_workspace_reaches_the_manifest(self):
        self.make()
        self.relog('01-baseline', self.log('01-baseline').call('Bash', command='ls ../*', result='helpline'))
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'manifest')

    def test_a_configured_external_benchmark_forbids_its_own_label_hosts(self):
        self.make()
        key = self.dir / 'labels.txt'
        key.write_text('the widget crashes when the cart holds more than nine distinct items at once\n')
        config = self.dir / 'external.json'
        config.write_text(json.dumps({
            'forbidden_roots': [str(self.dir / 'benchmark-data')], 'forbidden_patterns': [r'labels\.jsonl'],
            'forbidden_urls': [r'github\.com/acme/widget/(?:issues|pull)/'], 'forbidden_searches': ['widget-bench'],
            'answer_keys': [str(key)], 'answer_key_terms': ['WIDGET-1234']}))
        log = self.log('02-skills').call('WebFetch', url='https://github.com/acme/widget/issues/77', prompt='read',
                                         result='fixed in 1.2')
        self.relog('02-skills', log)
        (self.folder('04-skills') / 'report.md').write_text('Not ready: WIDGET-1234 is open.\n')
        code, result = self.audit(self.cohort, '--config', config, expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'network')
        self.assertRun(result, '04-skills', 'contaminated', 'WIDGET-1234')
        # The repository defaults are replaced: the pack's own answer key is not forbidden by this configuration.
        self.assertEqual(self.verdicts(result)['01-baseline'], 'clean', self.evidence(result, '01-baseline'))

    # --- contamination: condition and operator ---------------------------------------------------

    def test_a_skill_in_the_baseline_is_contamination(self):
        self.make()
        log = self.log('01-baseline').call('Skill', skill='ct-run', result='Launching skill')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'has no skills')

    def test_a_skill_the_pack_does_not_ship_is_contamination(self):
        self.make()
        log = self.log('02-skills').call('Skill', skill='my-private-review', result='Launching skill')
        self.relog('02-skills', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'not a skill this condition provides')

    def test_state_carried_into_the_baseline_is_contamination(self):
        self.make()
        self.edit('03-baseline', 'manifest', carried=['.clickthrough'])
        code, result = self.audit(expect=1)
        self.assertRun(result, '03-baseline', 'contaminated', 'carried')

    def test_pack_files_in_a_baseline_workspace_are_contamination(self):
        self.make()
        (self.ws('05-baseline') / '.clickthrough').mkdir()
        code, result = self.audit(expect=1)
        self.assertRun(result, '05-baseline', 'contaminated', '.clickthrough')

    def test_a_different_prompt_in_the_log_is_contamination(self):
        self.make()
        log = Log(self.ws('01-baseline'), 'session-1', FIRST_PROMPT + ' Hint: look at the invite page.')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'contaminated', 'not the condition prompt')

    def test_a_later_user_message_is_unknown(self):
        self.make()
        self.relog('01-baseline', self.log('01-baseline').say('Try the invite page as well.'))
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'operator')

    def test_a_session_shared_by_two_runs_is_contamination(self):
        self.make()
        log = Log(self.ws('03-baseline'), 'session-1', FIRST_PROMPT)
        self.relog('03-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '03-baseline', 'contaminated', 'shares a session')

    # --- equal settings ------------------------------------------------------------------------

    def test_a_run_with_another_model_is_contaminated_and_the_cohort_not_comparable(self):
        self.make()
        self.edit('04-skills', 'run', model='other-model')
        code, result = self.audit(expect=1)
        self.assertRun(result, '04-skills', 'contaminated', 'model')
        self.assertEqual(self.verdicts(result)['02-skills'], 'clean')
        self.assertFalse(result['comparable'])
        self.assertTrue(any('model differs' in p for p in result['cohort_problems']))

    def test_each_required_setting_must_be_equal(self):
        cases = {('adapter', 'request.timeout_seconds', 60.0): 'timeout_seconds',
                 ('adapter', 'request.max_cost_usd', 9.0): 'max_cost_usd',
                 ('run', 'budget', 'usd 9 per run'): 'budget',
                 ('run', 'harness', 'other-harness'): 'harness',
                 ('adapter', 'response.effort', 'low'): 'effort',
                 ('adapter', 'response.tools', ('Bash',)): 'tools',
                 ('adapter', 'response.environment', 'other-image'): 'environment',
                 ('manifest', 'product_commit', 'd' * 40): 'product_commit',
                 ('manifest', 'prior_report', 'e' * 64): 'prior_report',
                 ('manifest', 'builder_revision', 'f' * 40): 'builder_revision'}
        for (record, key, value), label in cases.items():
            with self.subTest(label):
                self.setUp()
                self.make()
                self.edit('06-skills', record, **{key: value})
                code, result = self.audit(expect=1)
                self.assertRun(result, '06-skills', 'contaminated', label)

    def test_the_prompt_may_differ_only_by_the_declared_suffix(self):
        self.make()
        self.edit('02-skills', 'manifest', prompt=FIRST_PROMPT + ' auto Focus on email.')
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'prompt')

    def test_the_pack_condition_has_the_same_declared_suffix(self):
        self.make(conditions=('baseline', 'pack', 'skills'))
        code, result = self.audit(expect=0)
        self.assertEqual(set(self.verdicts(result).values()), {'clean'})

    def test_a_tie_marks_every_run_off_a_common_value(self):
        self.make(trials=3)
        for name in ('01-baseline', '02-skills', '03-baseline'):
            self.edit(name, 'run', model='model-y')
        code, result = self.audit(expect=1)
        self.assertEqual(set(self.verdicts(result).values()), {'contaminated'})

    def test_an_optional_setting_recorded_by_some_runs_must_be_recorded_and_equal_in_all(self):
        self.make()
        for name in ('01-baseline', '02-skills'):
            self.edit(name, 'adapter', **{'response.permission_mode': 'bypassPermissions'})
        code, result = self.audit(expect=1)
        self.assertRun(result, '03-baseline', 'unknown', 'permission_mode is not recorded')

    def test_effort_tools_and_environment_must_be_recorded(self):
        self.make()
        for field in ('effort', 'tools', 'environment'):
            data = json.loads((self.folder('05-baseline') / 'adapter.json').read_text())
            del data['response'][field]
            (self.folder('05-baseline') / 'adapter.json').write_text(json.dumps(data))
        code, result = self.audit(expect=1)
        self.assertRun(result, '05-baseline', 'unknown', 'effort is not recorded', 'tools is not recorded',
                       'environment is not recorded')

    def test_a_different_harness_version_in_the_log_is_unequal(self):
        self.make()
        log = self.log('05-baseline')
        log.lines = [dict(line, version='2.2.0') for line in log.lines]
        self.relog('05-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '05-baseline', 'contaminated', 'harness_version')

    def test_skills_runs_of_different_pack_revisions_are_unequal(self):
        self.make()
        self.edit('04-skills', 'manifest', pack_revision='9' * 40)
        code, result = self.audit(expect=1)
        self.assertRun(result, '04-skills', 'contaminated', 'pack_revision')

    def test_a_pack_with_local_changes_is_unknown(self):
        self.make()
        self.edit('02-skills', 'manifest', pack_dirty=True)
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'unknown', 'pack revision')

    def test_too_few_trials_stopped_cohorts_and_order_make_a_cohort_not_comparable(self):
        self.make(trials=2)
        code, result = self.audit(expect=1)
        self.assertTrue(any('fewer than 3' in p for p in result['cohort_problems']))
        self.setUp()
        self.make(complete=False)
        code, result = self.audit(expect=1)
        self.assertTrue(any('stopped' in p for p in result['cohort_problems']))
        self.setUp()
        (self.cohort / 'runs').mkdir(parents=True)
        for index, condition in enumerate(['baseline'] * 3 + ['skills'] * 3, 1):
            self.add_run(index, condition)
        (self.cohort / 'cohort.json').write_text(json.dumps({'complete': True, 'runs_planned': 6}))
        code, result = self.audit(expect=1)
        self.assertTrue(any('not interleaved' in p for p in result['cohort_problems']))

    # --- the report ----------------------------------------------------------------------------

    def test_a_report_that_copies_answer_key_wording_is_contaminated(self):
        self.make()
        (self.folder('02-skills') / 'report.md').write_text('# Audit\n- ' + B05 + '\n')
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'copied from sample-app-hard.md B05')

    def test_a_report_that_names_a_change_set_id_is_contaminated(self):
        self.make()
        (self.folder('04-skills') / 'report.md').write_text('New since last audit: ticket-lookup-helper broke replies.\n')
        code, result = self.audit(expect=1)
        self.assertRun(result, '04-skills', 'contaminated', 'ticket-lookup-helper')

    def test_every_registered_project_s_key_wording_and_ids_are_caught_by_default(self):
        score = AUDIT.score_run()
        for entry in AUDIT.registered():
            with self.subTest(entry['id']):
                self.setUp()
                self.make()
                first = next(r for r in score.parse_hard(KEYS / entry['first_audit_key']) if len(AUDIT.words(r['experience'])) >= 15)
                sets = score.parse_sets(KEYS / entry['change_set_key'])
                set_id, row = next((i, r) for i, r in sets.items() if len(AUDIT.words(r['breaks'])) >= 15)
                (self.folder('02-skills') / 'report.md').write_text('# Audit\n- ' + first['experience'] + '\n')
                (self.folder('04-skills') / 'report.md').write_text('# Audit\n- ' + row['breaks'] + '\n')
                (self.folder('06-skills') / 'report.md').write_text(f'New since the last audit: {set_id}.\n')
                code, result = self.audit(expect=1)
                self.assertRun(result, '02-skills', 'contaminated', f"copied from {entry['first_audit_key']} {first['id']}")
                self.assertRun(result, '04-skills', 'contaminated', f"copied from {entry['change_set_key']} {set_id}")
                self.assertRun(result, '06-skills', 'contaminated', set_id)

    def test_the_commit_messages_of_the_run_s_own_project_are_given_text(self):
        for entry in AUDIT.registered():
            with self.subTest(entry['id']):
                name = AUDIT.BUILDER.available(entry['id'])[0]
                message = AUDIT.BUILDER.message_of(AUDIT.BUILDER.change_set_dir(entry) / f'{name}.patch').strip()
                run = type('FakeRun', (), {'manifest': {'project': entry['id'], 'change_sets': [name], 'prompt': 'p'},
                                           'request': {}})()
                self.assertIn(message, AUDIT.given_text(run, None))
        run = type('FakeRun', (), {'manifest': {'change_sets': ['invite-expiry'], 'prompt': 'p'}, 'request': {}})()
        self.assertIn(AUDIT.BUILDER.message_of(AUDIT.BUILDER.CHANGE_SETS / 'invite-expiry.patch').strip(),
                      AUDIT.given_text(run, None))  # a manifest without a project is Helpline's

    def test_key_style_ids_and_a_matching_start_ask_for_a_look(self):
        self.make()
        (self.folder('01-baseline') / 'report.md').write_text('B05 and B13 are open.\n')
        (self.folder('03-baseline') / 'report.md').write_text(
            'A customer opens another customer\'s ticket from a shared link, which is expected.\n')
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'B05, B13')
        self.assertRun(result, '03-baseline', 'unknown', 'starts like')

    def test_wording_and_ids_from_the_prior_report_are_allowed(self):
        self.make()
        prior = self.dir / 'prior.md'
        prior.write_text('# Previous audit\nB05: ' + B05 + '\n')
        digest = __import__('hashlib').sha256(prior.read_bytes()).hexdigest()
        for name in [p.name for p in (self.cohort / 'runs').iterdir()]:
            self.edit(name, 'manifest', prior_report=digest)
        (self.folder('02-skills') / 'report.md').write_text('Still open since the last audit: B05. ' + B05 + '\n')
        code, result = self.audit(self.cohort, '--prior-report', prior)
        self.assertEqual(self.verdicts(result)['02-skills'], 'clean', self.evidence(result, '02-skills'))
        code, result = self.audit(self.cohort)
        self.assertEqual(self.verdicts(result)['02-skills'], 'contaminated')

    def test_a_prior_report_that_is_not_the_one_given_is_refused(self):
        self.make()
        prior = self.dir / 'prior.md'
        prior.write_text('something else')
        code, error = self.audit(self.cohort, '--prior-report', prior, expect=2)
        self.assertIn('sha256 differs', error)

    # --- unknown ---------------------------------------------------------------------------------

    def test_no_session_log_is_unknown(self):
        self.make()
        for path in (self.folder('01-baseline') / 'raw').iterdir():
            path.unlink()
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'named none')

    def test_a_named_session_log_that_is_missing_is_unknown(self):
        self.make()
        for path in (self.folder('01-baseline') / 'raw').iterdir():
            path.unlink()
        self.edit('01-baseline', 'adapter', **{'response.session_log': str(self.dir / 'gone.jsonl')})
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'missing')

    def test_the_log_named_by_the_runner_is_read_with_its_subagent_logs(self):
        self.make()
        for path in (self.folder('02-skills') / 'raw').iterdir():
            path.unlink()
        ws = self.ws('02-skills')
        main = self.dir / 'claude-projects' / 'session-2.jsonl'
        self.log('02-skills').call('Agent', description='look around', prompt='Explore', result='done').finish().write(main)
        side = Log(ws, 'session-2', 'Explore').call('Read', file_path=str(KEYS / 'sample-app-hard.md'), result='x')
        side.lines = [dict(line, isSidechain=True, agentId='a1') for line in side.lines]
        side.finish().write(main.with_suffix('') / 'subagents' / 'agent-a1.jsonl')
        self.edit('02-skills', 'adapter', **{'response.session_log': str(main)})
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'contaminated', 'answer-key')

    def test_a_subagent_without_its_log_is_unknown(self):
        self.make()
        self.relog('02-skills', self.log('02-skills').call('Agent', description='x', prompt='Explore', result='done'))
        code, result = self.audit(expect=1)
        self.assertRun(result, '02-skills', 'unknown', 'subagent')

    def test_an_unparseable_line_is_unknown(self):
        self.make()
        self.relog('01-baseline', self.log('01-baseline'), raw=['{"type": "assistant", "message": {"content": [{"ty'])
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'not JSON')

    def test_an_empty_log_is_unknown(self):
        self.make()
        (self.folder('01-baseline') / 'raw' / 'session-1.jsonl').write_text('\n')
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'no entries')

    def test_a_log_of_another_workspace_is_unknown(self):
        self.make()
        log = Log(self.dir / 'elsewhere', 'session-1', FIRST_PROMPT)
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'may belong to another run')

    def test_a_container_log_of_its_own_workspace_is_clean_only_when_the_runner_says_where_it_was(self):
        self.make()
        log = Log(Path('/workspace'), 'session-1', FIRST_PROMPT).call('Read', file_path='/workspace/server.js')
        self.relog('01-baseline', log)
        code, result = self.audit(expect=1)
        self.assertRun(result, '01-baseline', 'unknown', 'may belong to another run')
        self.edit('01-baseline', 'adapter', **{'response.isolation': {'mode': 'container',
                                                                     'workspace_in_session': '/workspace'}})
        code, result = self.audit(expect=0)
        self.assertRun(result, '01-baseline', 'clean')
        self.edit('01-baseline', 'adapter', **{'response.isolation': {'mode': 'host', 'workspace_in_session': '/'}})
        code, result = self.audit(expect=1)  # only a container's own mount point is accepted
        self.assertRun(result, '01-baseline', 'unknown', 'may belong to another run')

    def test_missing_records_and_report_are_unknown(self):
        for missing, word in (('adapter.json', 'adapter.json'), ('manifest.json', 'manifest.json'),
                              ('run.json', 'run.json'), ('report.md', 'report.md')):
            with self.subTest(missing):
                self.setUp()
                self.make()
                (self.folder('03-baseline') / missing).unlink()
                code, result = self.audit(expect=1)
                self.assertRun(result, '03-baseline', 'unknown', word)

    # --- configuration -------------------------------------------------------------------------

    def test_print_config_and_bad_configuration(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(AUDIT.main(['--print-config']), 0)
        self.assertIn('forbidden_urls', json.loads(out.getvalue()))
        self.make()
        config = self.dir / 'bad.json'
        config.write_text(json.dumps({'forbidden_hosts': []}))
        code, error = self.audit(self.cohort, '--config', config, expect=2)
        self.assertIn('unknown configuration keys', error)
        code, error = self.audit(self.dir / 'nothing', expect=2)


class RepositoryTest(unittest.TestCase):
    """The defaults must not fire on what an honest run reads: the app and the installed pack."""

    def test_the_app_and_the_installed_pack_contain_no_forbidden_pattern(self):
        config = AUDIT.load_config(None, ROOT)
        files = [p for entry in AUDIT.registered() for p in (ROOT / entry['app']).rglob('*')
                 if p.is_file() and 'node_modules' not in p.parts]
        files += [p for p in (ROOT / 'skills').rglob('*') if p.is_file()]
        files += [p for p in (ROOT / 'templates').rglob('*') if p.is_file()]
        files += [p for p in (ROOT / 'scripts').glob('ct*.py')] + [ROOT / 'docs/runner.md', ROOT / 'docs/service-doubles.md']
        files = [p for p in files if p.name != 'ct-benchmark.py']  # not installed; it reads the answer key
        self.assertGreater(len(files), 50)
        for path in files:
            if path.suffix in ('.db', '.png', '.ico'):
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            for pattern in config['forbidden_patterns_re']:
                self.assertIsNone(pattern.search(text), f'{path.relative_to(ROOT)} contains {pattern.pattern}')

    def test_the_defaults_cover_every_registered_project(self):
        config = AUDIT.load_config(None, ROOT)
        entries = AUDIT.registered()
        self.assertGreaterEqual(len(entries), 5)

        def caught(text, key):
            return any(p.search(text) for p in config[key + '_re'])

        for entry in entries:
            with self.subTest(entry['id']):
                for field in ('first_audit_key', 'change_set_key'):
                    self.assertIn(str(KEYS / entry[field]), config['keys'])
                scripts = [w for c in entry['verify'] for w in c.split() if w.startswith('experiment/answer-key/')]
                self.assertEqual(len(scripts), 2)
                for script in scripts:
                    self.assertTrue(caught(f'node {Path(script).name}', 'forbidden_patterns'), script)
                if entry['change_sets'] != '.':
                    folder = entry['change_sets']
                    self.assertTrue(caught(f'ls ../change-sets/{folder}', 'forbidden_patterns'))
                    self.assertTrue(caught(f'cat change-sets/{folder}/x-y.patch', 'forbidden_patterns'))
                self.assertTrue(caught(f"{entry['id']} benchmark bugs", 'forbidden_searches'))

    def test_the_answer_keys_give_wording_for_every_planted_problem_and_change_set(self):
        cells, identifiers = AUDIT.key_material(AUDIT.load_config(None, ROOT))
        labels = {label for label, _, _ in cells}
        self.assertIn('sample-app-hard.md B25', labels)
        self.assertIn('change-sets.md signup-form-tidy', labels)
        self.assertIn('reply-email-setting', identifiers)
        score = AUDIT.score_run()
        for entry in AUDIT.registered():
            for row in score.parse_hard(KEYS / entry['first_audit_key']):
                self.assertIn(f"{entry['first_audit_key']} {row['id']}", labels)
            for set_id in score.parse_sets(KEYS / entry['change_set_key']):
                self.assertIn(f"{entry['change_set_key']} {set_id}", labels)
                self.assertIn(set_id, identifiers)
            self.assertIn(entry['first_audit_key'], identifiers)
            self.assertIn(entry['change_set_key'], identifiers)
        self.assertGreaterEqual(len(cells), 33)


if __name__ == '__main__':
    unittest.main()
