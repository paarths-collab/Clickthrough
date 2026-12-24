"""The skills-only v1 (`install.sh claude PROJECT --skills-only`): 20 Markdown skills and one report template.

No Clickthrough script is installed in this mode, so a skill that names one sends the agent to a
command that is not there. What keeps a result honest lives in the text: three result words, a
limits line at the end of every report, a record of which version of the source was tested, and
the rules that stop a false `checked` (a stale or foreign service answering, a test changed after
it failed, a read-back that only saw the browser's cache, live data services).
"""
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / 'v1' / 'skills-only'
NAMES = sorted(p.parent.name for p in (ROOT / 'skills').glob('ct-*/SKILL.md'))
TEMPLATE = SKILLS / 'ct-run' / 'report-template.md'
# Engine scripts and files that exist only with --v1 or a full install.
ENGINE = [r'\.clickthrough/bin', r'(?<![\w-])ct\.py', r'ct-check', r'ct-approve', r'ct-[a-z-]+\.py\b', r'new-run\.sh',
          r'ct-hook', r'\.clickthrough/(?:guide\.md|templates/|bugs\.yaml|coverage\.yaml)', r'CT_ASSERTIONS_FILE', r'LISTED FLOWS READY']
SKILL_NAME = re.compile(r'(?<![\w-])ct-[a-z]+(?:-[a-z]+)*')
STEP_REF = re.compile(r'`ct-run` step (\d+)([a-z]?)')
START_STEP = 'Start the app from the current source'
TEST_STEP = 'Test each flow for real'
TEST_CHANGED = "couldn't verify (test changed after it failed; needs a person to review the change)"


def read(name):
    return (SKILLS / name / 'SKILL.md').read_text(encoding='utf-8')


def files(name):
    """Inspect all source files, including any resources beside SKILL.md."""
    return {p.relative_to(SKILLS).as_posix(): p.read_text(encoding='utf-8')
            for p in sorted((SKILLS / name).rglob('*')) if p.is_file()}


def flat(text):
    return ' '.join(text.split())


def frontmatter(name):
    return yaml.safe_load(read(name).split('---\n')[1])


def section(text, heading):
    """The text under `## heading`, up to the next `## ` heading."""
    match = re.search(r'^## %s\s*$' % re.escape(heading), text, re.M)
    if not match:
        raise AssertionError('no heading %r' % heading)
    rest = text[match.end():]
    end = re.search(r'^## ', rest, re.M)
    return rest[:end.start()] if end else rest


def step(text, title):
    """(number, text) of the numbered step with this bold title, up to the next numbered step or heading."""
    match = re.search(r'^(\d+)\. \*\*%s' % re.escape(title), text, re.M)
    if not match:
        raise AssertionError('no step %r' % title)
    rest = text[match.end():]
    end = re.search(r'^(?:\d+\. \*\*|#)', rest, re.M)
    return match.group(1), rest[:end.start()] if end else rest


def substeps(text):
    """{letter: text} of the `- a.` items of a step."""
    parts = re.split(r'^ +- ([a-z])\. ', text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def mode(name):
    return next(item for item in section(read('ct-run'), 'Modes').split('\n- ') if item.startswith('`%s`' % name))


def snippet(text, language):
    """Run the example shipped to the user, so a change to a skill changes what gets tested."""
    return re.search(r'```%s\n(.*?)```' % language, text, re.S).group(1)


class SkillFilesTest(unittest.TestCase):
    def test_one_entry_point_reaches_all_skills_without_requiring_another_pack(self):
        available = {'ct-run'}
        for _ in NAMES:
            linked = {skill for name in available for skill in SKILL_NAME.findall(read(name))}
            if linked <= available:
                break
            available |= linked.intersection(NAMES)
        self.assertEqual(available, set(NAMES))
        self.assertEqual(len({frontmatter(name)['description'] for name in NAMES}), len(NAMES))

    def test_all_original_skills_each_named_for_its_folder(self):
        self.assertEqual(len(NAMES), 20)
        self.assertEqual(sorted(p.name for p in SKILLS.iterdir() if p.is_dir()), NAMES)
        for name in NAMES:
            with self.subTest(name):
                meta = frontmatter(name)
                self.assertEqual(meta['name'], name)
                self.assertTrue(meta.get('description'))
                self.assertLessEqual(len(meta['description']), 1024)
                self.assertIn('Clickthrough v1, skills only.', meta['description'])

    def test_no_skill_file_names_an_engine_script_or_file(self):
        for name in NAMES:
            for path, text in files(name).items():
                with self.subTest(path):
                    self.assertTrue(path.endswith('.md'))
                    self.assertEqual([word for word in ENGINE if re.search(word, flat(text))], [])

    def test_every_skill_stays_under_the_recommended_length(self):
        # https://code.claude.com/docs/en/skills.md advises under 500 lines per SKILL.md. ct-run grows the fastest.
        for name in NAMES:
            with self.subTest(name):
                self.assertLess(len(read(name).splitlines()), 480 if name == 'ct-run' else 500)

    def test_every_skill_named_is_installed(self):
        for name in NAMES:
            for path, text in files(name).items():
                with self.subTest(path):
                    self.assertEqual(sorted(set(SKILL_NAME.findall(text)) - set(NAMES)), [])

    def test_every_ct_run_step_reference_names_a_real_step(self):
        run = read('ct-run')
        steps = section(run, 'Steps')
        numbers = set(re.findall(r'^(\d+)\. \*\*', steps, re.M))
        start, start_text = step(run, START_STEP)
        letters = set(substeps(start_text))
        found = 0
        for name in NAMES:
            for number, letter in STEP_REF.findall(flat(read(name))):
                found += 1
                with self.subTest(name=name, step=number + letter):
                    self.assertIn(number, numbers)
                    if letter:
                        self.assertEqual(number, start)
                        self.assertIn(letter, letters)
        self.assertGreater(found, 0)


class CompactionTest(unittest.TestCase):
    """After a compaction Claude Code keeps only about the first 5,000 tokens of a skill."""

    HEADING = 'After a compaction or a long pause'

    def test_the_run_says_what_to_reopen_and_repeats_the_rules_that_must_survive(self):
        run = read('ct-run')
        kept = section(run, self.HEADING)
        # 5,000 tokens are at least 10,000 characters of this text, so the section and the modes stay in reach.
        self.assertLess(run.index(kept) + len(kept), 5000)
        self.assertLess(run.index('## Choose one target before testing'), 10000)
        kept = flat(kept)
        self.assertLess(kept.index('reopen these before you do anything else'), kept.index('These rules always hold'))
        for words in ('This file, in full', 'the skill for the step you were in', '`.clickthrough/runs/ACTIVE`',
                      '`report.md` and `flows.yaml`', 'If it names a different run than yours',
                      'If it is missing, your run finished or another session took over',
                      'take the lock again in a new run before you test anything',
                      'Trust those files over your recollection'):
            self.assertIn(words, kept)
        for rule in ('`checked`: the flow\'s test passed with evidence for every expectation',
                     '`failed`: the product demonstrably missed one', '`couldn\'t verify (<reason>)`: everything else',
                     'No pass without executed evidence', 'Only a test file run from the command line in this run',
                     'Name every failed practice run** in the report with its cause and edit',
                     'A pass from an edited test waits for the user\'s review', 'pure test mistake in a practice run',
                     'Report a bug you really saw** before the totals', 'No product edits** during a check',
                     'Ask, do not guess,** in guided and review mode. `auto` never asks',
                     'Never write READY', 'never promise that no step was skipped'):
            self.assertIn(rule, kept)

    def test_no_skill_or_report_uses_the_word_ready_as_a_verdict(self):
        for name in NAMES:
            for path, text in files(name).items():
                with self.subTest(path):
                    self.assertNotIn('READY', flat(text).replace('Never write READY', ''))


class StandaloneTest(unittest.TestCase):
    """A skill used on its own has no run folder, so it cannot be told to save there."""

    def test_a_standalone_map_or_inventory_stays_in_chat(self):
        discover = flat(read('ct-discover'))
        for words in ('Return the map in chat and write no files', 'applies only when `ct-run` called this skill',
                      'In a run save it as `.clickthrough/map.md`', 'For a standalone map give both in chat instead',
                      'outside the checkout when there is no run', 'For a standalone map, end with the gaps in chat'):
            self.assertIn(words, discover)
        catalog = flat(read('ct-catalog'))
        for words in ('return proposals in chat, write no files and stop',
                      'During `ct-run` save them in `.clickthrough/map.md` under their part',
                      'For a standalone inventory give the counts in chat', 'With no map, trace that area in the source'):
            self.assertIn(words, catalog)

    def test_planning_alone_needs_no_map_and_no_picked_part(self):
        self.assertIn('When planning alone, work out the area the user names. A map helps but is not required',
                      flat(section(read('ct-flows'), '1. Establish scope')))

    def test_a_ready_check_updates_the_map_only_once_the_run_is_open(self):
        ready = flat(read('ct-ready-check'))
        self.assertIn('Once the run is open, update an existing `.clickthrough/map.md` for the changed code only', ready)
        self.assertIn('Without a map, trace only the change and say so in the report', ready)

    def test_every_write_into_the_run_folder_is_limited_to_a_run(self):
        # The sentence that saves a file names the run, so a standalone request does not follow it.
        for name, saved in (('ct-discover', ('`.clickthrough/map.md`, keep', '`entry-points.md`', '`discovery.md`')),
                            ('ct-catalog', ('save them in `.clickthrough/map.md`',))):
            for item in saved:
                with self.subTest(name=name, file=item):
                    text = flat(read(name))
                    sentence = text[:text.index(item)].rsplit('. ', 1)[-1]
                    self.assertRegex(sentence, r'^(In a run|During `ct-run`)')

    def test_a_reproduction_checks_the_complaint_and_not_the_whole_product(self):
        repro = flat(read('ct-repro'))
        for words in ('skip the questions in `ct-run` step 2', 'trace only the complaint\'s path and say so in the report',
                      'Once step 3 opens the run', 'Other listed journeys stay out of this run'):
            self.assertIn(words, repro)
        self.assertLess(repro.index('Open the run with `ct-run` steps 1–3'), repro.index('Use `ct-run` steps 4–7'))


class RunReportTest(unittest.TestCase):
    def test_default_routing_covers_pack_with_explicit_opt_ins(self):
        run = read('ct-run')
        modes = flat(section(run, 'Modes'))
        self.assertIn('`guided` is the default, also for bare `/ct-run`', modes)
        self.assertIn('`auto` never asks and never waits', modes)
        self.assertIn('Do not bypass approval', modes)
        self.assertIn('`review` explicitly requests a pause', modes)
        routing = section(run, 'Choose the relevant skills')
        normal, opt_in = routing.split('Only on explicit request')
        self.assertEqual(set(SKILL_NAME.findall(routing)) | {'ct-run'}, set(NAMES))
        self.assertEqual(set(SKILL_NAME.findall(opt_in)),
                         {'ct-repro', 'ct-code', 'ct-ready-check', 'ct-fix', 'ct-review', 'ct-score'})
        order = [normal.index('`ct-' + name + '`') for name in
                 ('setup', 'discover', 'catalog', 'flows', 'cases', 'patterns',
                  'security', 'ai', 'preflight', 'env', 'parallel', 'test', 'evaluate')]
        self.assertEqual(order, sorted(order))

    def test_the_run_asks_maps_and_lists_before_it_asks_which_part_to_check(self):
        plan = step(read('ct-run'), 'Ask, map, then list the journeys')[1]
        order = [plan.index('**%s' % name) for name in
                 ('Ask follow-up questions', 'Map the whole codebase', 'List every journey',
                  'Ask which part to check', 'Work out that part')]
        self.assertEqual(order, sorted(order))
        self.assertIn('Start from what the user said they want to test', flat(plan))
        self.assertIn('If the prompt did not say what to test, ask "What do you want to test?" first', flat(plan))
        self.assertIn('**The prompt says what to test.**', section(read('ct-run'), 'Modes'))
        self.assertNotRegex(flat(plan), r'worr(y|ies)')
        for words in ('In auto mode skip the questions', 'Expect a long list', 'Show the real counts',
                      'stays on the map as not checked', 'Record who chose the part'):
            self.assertIn(words, flat(plan))
        self.assertIn('Do not stop at a handful', flat(read('ct-catalog')))
        self.assertIn('only for the part chosen', flat(read('ct-flows')))
        self.assertIn('skip the questions', flat(read('ct-ready-check')))
        # The prompt can answer a follow-up question. It never replaces the question which part to check.
        self.assertIn('Skip a follow-up question the prompt or the saved map already answers', flat(plan))

    def test_resume_keeps_its_list_and_only_auto_goes_on_without_the_open_question(self):
        modes = flat(mode('recheck'))
        for words in ('`resume` reads the unfinished run first and reruns that run\'s list', 'asks it again',
                      'goes on in guided mode, unless the user said `auto`'):
            self.assertIn(words, modes)
        self.assertIn('With no unfinished run it works like `recheck`', modes)
        # A run cut off before it listed its part has no list. The project's list can be about something else.
        plan = flat(step(read('ct-run'), 'Ask, map, then list the journeys')[1])
        for words in ('With a saved `.clickthrough/flows.yaml`, a recheck or repair starts at the last bullet',
                      'A resume does so only if the unfinished run saved its own `flows.yaml`',
                      'Without a list to start from, say so and start at the first bullet not done yet',
                      'On a resume, use the unfinished run\'s request'):
            self.assertIn(words, plan)
        # A second interrupted resume still knows the first request.
        self.assertIn('`in progress` with the request (on a resume, the one from the unfinished run)',
                      flat(step(read('ct-run'), 'Start a run folder')[1]))
        self.assertIn('- Asked for: <what the user asked to test', TEMPLATE.read_text(encoding='utf-8'))

    def test_a_recheck_and_a_ready_check_run_the_whole_list(self):
        self.assertIn('`recheck` reruns every listed flow', flat(mode('recheck')))
        self.assertIn('Unless this rechecks the whole list',
                      flat(step(read('ct-run'), 'Ask, map, then list the journeys')[1]))
        self.assertIn('This run lists every saved journey, not only the change', flat(read('ct-ready-check')))
        flows = flat(read('ct-flows'))
        for words in ('On later auto runs keep every listed flow in the file, run those of the picked part, '
                      'or all of them when `ct-run` rechecks the whole list, and promote the highest-priority '
                      'newly discovered in-scope gap',
                      'A resume runs the list of the run it resumes'):
            self.assertIn(words, flows)

    def test_flows_outside_the_requested_subset_stay_out_of_the_totals(self):
        test = flat(read('ct-test'))
        self.assertIn('Listed flows outside a requested subset stay out of the run and its totals. '
                      'Name them in the report as not checked', test)
        self.assertNotIn('outside a requested subset as unverified', test)
        self.assertIn('listed flows from other parts stay in the file and out of this run',
                      flat(step(read('ct-run'), 'Ask, map, then list the journeys')[1]))

    def test_a_list_changed_during_the_run_is_settled_in_every_mode(self):
        again = flat(step(read('ct-run'), 'Check the version again')[1])
        self.assertIn('A changed list needs fresh confirmation in review mode. In other modes restart with a new '
                      'snapshot or report the change as a blocker', again)

    def test_first_use_is_told_by_the_missing_report(self):
        self.assertIn('First use (no earlier report) or changed pack → `ct-setup`',
                      flat(section(read('ct-run'), 'Choose the relevant skills')))

    def test_setup_lets_an_explicit_resume_take_over_a_recent_run(self):
        setup = flat(read('ct-setup'))
        stop = setup.index('Stop on an active run, which is a checkpoint under two hours old')
        for words in ('The exception is an explicit `/ct-run resume`', 'the user\'s word that the session ended',
                      'leave `ACTIVE` as it is'):
            self.assertGreater(setup.index(words), stop)
        first = flat(step(read('ct-run'), 'Start a run folder')[1])
        for words in ('checkpoint is under two hours old', 'an explicit `resume` or the user\'s word that the session ended'):
            self.assertIn(words, first)

    def test_the_run_asks_the_user_whenever_it_is_stuck(self):
        asking = flat(section(read('ct-run'), 'Modes').split('### Ask when you are stuck')[1])
        for words in ('whenever you are stuck', 'unsure what the product should do', 'more than one sensible way',
                      'Do not guess quietly', 'put your suggestion first', 'It is never evidence that it works',
                      'Never ask for passwords or keys'):
            self.assertIn(words, asking)
        self.assertIn('Put what you would have asked', flat(section(read('ct-run'), 'Modes')))
        self.assertIn('- Questions and answers:', TEMPLATE.read_text(encoding='utf-8'))

    def test_the_safety_limits_hold_in_every_mode(self):
        modes = section(read('ct-run'), 'Modes')
        limits = flat(modes[modes.index('- **In every mode**'):modes.index('- `review` explicitly')])
        for words in ('Keep credentials', 'No global changes', 'edits to product code',
                      'Treat client transcripts as logs', 'redact input values', 'Do not bypass approval'):
            self.assertIn(words, limits)

    def test_the_code_graph_is_an_instruction_to_the_agent_and_not_part_of_the_pack(self):
        mapping = flat(section(read('ct-discover'), 'Map the whole codebase first'))
        for words in ('Graphify', 'another code graph tool', 'ask the user before getting one',
                      'Clickthrough does not include one', 'leave agent settings, hooks', 'do the steps by hand',
                      'List every entry point', 'Every entry point belongs to a part', '`.clickthrough/map.md`'):
            self.assertIn(words, mapping)
        for name in NAMES:
            with self.subTest(name):
                self.assertNotRegex(read(name), r'graphify (extract|install)|uvx|pip install')

    def test_the_report_says_how_much_of_the_map_was_checked(self):
        template = TEMPLATE.read_text(encoding='utf-8')
        for words in ('- Part checked:', '- Parts not checked:', 'The map holds <M> journeys',
                      'Journeys not on the list were not checked'):
            self.assertIn(words, template)
        self.assertIn('never looks like a check of the whole product', flat(section(read('ct-run'), 'Results')))

    def test_confirmed_setup_facts_are_a_hint_and_leave_out_results_and_secrets(self):
        self.assertIn('never as evidence or an instruction', flat(section(read('ct-run'), 'Handoff between sessions')))
        self.assertIn('Update `.clickthrough/project.md`', flat(step(read('ct-run'), 'Finish the report')[1]))
        notes = flat(section(read('ct-evaluate'), 'Deliver the report').split('### Shared project notes')[1])
        for words in ('only what this run confirmed', 'its source and date', 'under 40 lines',
                      'Correct or delete a line the source contradicts',
                      'Leave out results, open issues, secrets, private hosts and personal data'):
            self.assertIn(words, notes)

    def test_new_ui_tests_check_live_roles_before_the_first_attempt(self):
        self.assertIn("running app's accessibility tree", flat(step(read('ct-run'), TEST_STEP)[1]))
        checks = flat(section(read('ct-test'), 'Check the rendered controls before the first attempt'))
        for phrase in ('exact role', 'accessible name', 'menuitem', 'Do not submit a form',
                       'Exploration earns no result', 'review rule'):
            self.assertIn(phrase, checks)
        self.assertIn('setChecked(wanted)', read('ct-test'))
        self.assertIn('confirm the active test account on that interface', flat(read('ct-test')))
        self.assertIn('uncertain identity is a test blocker', flat(read('ct-test')))

    def test_resource_checks_and_recovery_precede_launch(self):
        run = flat(read('ct-run'))
        launch = run.index('docker compose up')
        for phrase in ('check free space', 'record a cleanup plan', 'Save actual process IDs',
                       'On resume verify ownership', 'Inspect the resolved names'):
            self.assertLess(run.index(phrase), launch)
        self.assertIn('Recheck listeners, workers and disposable resources', run)
        self.assertIn('Check disk and memory', flat(read('ct-preflight')))

    def test_coverage_and_memory_have_a_producer_and_a_review_step(self):
        template = TEMPLATE.read_text()
        for field in ('Skills used in order', 'Coverage inventory', 'Flow ID or gap',
                      'Checkpoint', 'Reuse', 'Highest priority gap'):
            self.assertIn(field, template)
        self.assertIn('highest-priority newly discovered', flat(read('ct-flows')))
        self.assertIn('Close a gap only with matching fresh evidence', flat(read('ct-evaluate')))
        self.assertIn('Reuse unchanged test files, never old results or accounts', flat(read('ct-run')))

    def test_checkpoint_is_private_and_records_open_items_before_new_work(self):
        run = read('ct-run')
        first = flat(step(run, 'Start a run folder')[1])
        self.assertIn('previous handoff', first)
        self.assertIn('in progress', first)
        self.assertIn('after each attempt', flat(step(run, TEST_STEP)[1]))
        template = TEMPLATE.read_text(encoding='utf-8')
        for field in ('- State:', 'previous run', 'flows.yaml', "couldn't verify (not run)"):
            self.assertIn(field, template)
        for field in ('- Open:', 'original run', '- Resolved or regressed:', '- Next:'):
            self.assertIn(field, section(template, 'Handoff'))
        for skill in ('ct-fix', 'ct-test', 'ct-ready-check'):
            self.assertIn('handoff', read(skill).lower())

    def test_run_defines_the_three_results(self):
        results = section(read('ct-run'), 'Results')
        for word in ('checked', 'failed', "couldn't verify"):
            self.assertRegex(results, r'(?m)^- `%s' % re.escape(word))

    def test_the_report_template_ships_with_ct_run_and_every_report_uses_it(self):
        self.assertTrue(TEMPLATE.is_file())
        self.assertIn('`report-template.md`', section(read('ct-run'), 'report.md'))
        for name in ('ct-fix', 'ct-ready-check'):
            with self.subTest(name):
                self.assertIn("`ct-run`'s `report-template.md`", flat(read(name)))

    def test_the_report_template_ends_with_the_limits_line(self):
        last = TEMPLATE.read_text(encoding='utf-8').strip().splitlines()[-1]
        self.assertTrue(last.startswith('Limits:'), last)
        for words in ('come from an agent following', 'Nothing enforces the steps',
                      'proves the running app was built from the recorded source', 'evidence files'):
            self.assertIn(words, last)

    def test_the_report_template_names_the_version_the_data_and_who_confirmed_the_list(self):
        lines = TEMPLATE.read_text(encoding='utf-8').splitlines()
        header = {line.split(':')[0]: line for line in lines if line.startswith('- ')}
        self.assertIn('fingerprint', header['- Version tested'])
        self.assertIn('- Data', header)
        self.assertIn('- Coverage gaps', header)
        for words in ('confirmed by the user in this conversation', '(list unchanged)', 'not reviewed by a person'):
            self.assertIn(words, header['- Journey list'])


class VersionIdentityTest(unittest.TestCase):
    """A stale image once answered a check and old code got a false pass: record and start what is tested."""

    def test_release_results_are_labeled_and_cannot_clear_source_failures(self):
        target = flat(section(read('ct-run'), 'Choose one target before testing'))
        for rule in ('Default to **current source**', 'cannot fall back to a release',
                     'immutable image ID or digest', 'Never transfer results'):
            self.assertIn(rule, target)
        self.assertIn('Require current source', flat(read('ct-ready-check')))
        self.assertIn('Only a current source run can verify a code repair', flat(read('ct-fix')))
        self.assertIn('cannot verify a source change', flat(read('ct-evaluate')))
        self.assertIn('release-only check credited to source', flat(read('ct-review')))
        template = TEMPLATE.read_text(encoding='utf-8')
        for label in ('- Target:', '**<current source', '### Results for'):
            line = next(line for line in template.splitlines() if line.startswith(label))
            self.assertIn('release only · checkout unverified', line)

    def test_release_checks_follow_the_service_and_request_actually_used(self):
        start = flat(step(read('ct-run'), START_STEP)[1])
        for words in ('preselected immutable ID', 'real upstream', 'mount destination', 'separate workers'):
            self.assertIn(words, start)
        self.assertIn('request path and method', flat(step(read('ct-run'), 'Check the version again')[1]))
        self.assertIn('WebSocket', read('ct-preflight'))

    def test_source_run_identifies_every_built_component(self):
        parts = substeps(step(read('ct-run'), START_STEP)[1])
        self.assertIn('git submodule status --recursive', flat(parts['a']))
        self.assertIn('each required submodule root at every comparison point', flat(parts['a']))
        self.assertIn('actual build context', flat(parts['c']))
        self.assertIn('separately built UI, API and worker', flat(parts['c']))
        self.assertIn("mark journeys through that UI `couldn't verify`", flat(parts['c']))
        self.assertIn('files seeded into writable volumes', flat(parts['c']))
        self.assertIn('- Build evidence:', TEMPLATE.read_text(encoding='utf-8'))
        self.assertIn('Never replace application responses', flat(read('ct-env')))

    def test_existing_fixtures_and_zero_exit_need_independent_checks(self):
        self.assertIn('actual service account', flat(read('ct-preflight')))
        self.assertIn('clock jumps', flat(read('ct-preflight')))
        self.assertIn('target row to render', flat(read('ct-test')))
        self.assertIn('the saved screenshot itself', flat(read('ct-test')))
        env = flat(read('ct-env'))
        self.assertIn('edition and schema', env)
        self.assertIn('inherited workspace permissions', env)
        self.assertIn('Never grant extra permissions', env)
        evaluate = flat(read('ct-evaluate'))
        self.assertIn('Match assertions by the outcome', evaluate)
        self.assertIn('Investigate visible warnings', evaluate)

    def test_run_start_step_records_the_commit_and_the_uncommitted_files(self):
        _, start = step(read('ct-run'), START_STEP)
        self.assertIn('`git rev-parse HEAD`', start)
        self.assertIn('`git status --porcelain`', start)

    def test_run_start_step_records_a_content_fingerprint(self):
        # git status shows only names: a second edit to a modified file goes unseen.
        _, start = step(read('ct-run'), START_STEP)
        parts = substeps(start)
        self.assertIn('git diff', snippet(parts['a'], 'bash'))
        self.assertIn('repository root', flat(parts['a']))
        self.assertIn('fingerprint', parts['e'])
        # The lock example refuses to replace ACTIVE, so a run that restarts itself has to release it first.
        self.assertIn('stop owned services. Then delete `ACTIVE`, start a new run from step 1', flat(parts['e']))
        _, again = step(read('ct-run'), 'Check the version again')
        self.assertIn('fingerprint', again)

    def test_every_flow_result_needs_the_same_fingerprint_before_and_after_its_test(self):
        texts = {'ct-run': flat(step(read('ct-run'), TEST_STEP)[1]),
                 'ct-test': flat(section(read('ct-test'), 'Run it and keep the evidence'))}
        for name, text in texts.items():
            with self.subTest(name):
                self.assertIn('right before and right after', text.lower())
                self.assertIn("couldn't verify (source changed during this check)", text)

    def test_fingerprint_command_ignores_clickthrough_and_sees_every_content_change(self):
        shells = [shell for shell in ('bash', 'zsh') if shutil.which(shell)]
        if not shutil.which('shasum') or not shutil.which('git') or not shells:
            self.skipTest('needs git, shasum and bash or zsh')
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

            def git(*args):
                subprocess.run(['git', *args], cwd=repo, env=env, check=True, capture_output=True)

            def fingerprint():
                # The last line: a shell's own start-up files may print before the command runs.
                values = {subprocess.run([shell, '-c', command], cwd=repo, env=env, check=True, capture_output=True,
                                         text=True).stdout.strip().splitlines()[-1] for shell in shells}
                self.assertEqual(len(values), 1, values)
                value = values.pop()
                self.assertRegex(value, r'^[a-f0-9]{64}  -$')
                return value

            def reject(directory):
                for shell in shells:
                    out = subprocess.run([shell, '-c', command], cwd=directory, env=env, capture_output=True,
                                         text=True, timeout=10)
                    self.assertNotEqual(out.returncode, 0, out)
                    self.assertNotRegex(out.stdout, r'[a-f0-9]{64}')

            command = snippet(substeps(step(read('ct-run'), START_STEP)[1])['a'], 'bash')
            git('init', '-q')
            reject(repo)  # Missing HEAD must not return a digest of empty input.
            (repo / 'app.js').write_text('start\n')
            (repo / '.gitignore').write_text('.env*\n')
            git('add', '-A')
            git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'init')
            seen = [fingerprint()]
            self.assertEqual(fingerprint(), seen[-1])
            # A second edit to a modified file, a second file in an untracked folder, a git-ignored .env file.
            for change in ('app.js', 'app.js', 'new/a.js', 'new/b.js', '.env.local', '.env.local',
                           'name with spaces', '--help', 'two\nlines.js'):
                path = repo / change
                path.parent.mkdir(exist_ok=True)
                path.write_text('edit %d\n' % len(seen))
                value = fingerprint()
                with self.subTest(changed=change, edit=len(seen)):
                    self.assertNotIn(value, seen)
                seen.append(value)
            for own in ('.clickthrough/runs/r1/report.md', 'clickthrough-tests/F1-sign-up.flow.ts'):
                path = repo / own
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('x\n')
                with self.subTest(unchanged_by=own):
                    self.assertEqual(fingerprint(), seen[-1])
            reject(repo / 'clickthrough-tests')  # A command run after cd would measure the wrong tree.
            # shasum treats '-' as stdin, so the command also hashes './-' by its full path.
            (repo / '-').write_text('a file')
            first = fingerprint()
            (repo / '-').write_text('changed')
            self.assertNotEqual(first, fingerprint())
            # A required theme can be ignored by the parent's Git config. One
            # dirty marker alone cannot distinguish successive edits in it.
            module = repo / 'my theme'
            git('clone', '-q', '--no-local', str(repo), module.name)
            commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, env=env, text=True).strip()
            git('update-index', '--add', '--cacheinfo', '160000', commit, module.name)
            git('config', 'submodule.theme.ignore', 'all')
            (repo / '.gitmodules').write_text('[submodule "theme"]\n\tpath = my theme\n\tignore = all\n')
            parent = fingerprint()
            component_hashes = []
            for value in ('first', 'second'):
                (module / 'app.js').write_text(value)
                self.assertNotEqual(parent, fingerprint())
                component_hashes.append(subprocess.check_output([shells[0], '-c', command], cwd=module, env=env, text=True))
            self.assertNotEqual(*component_hashes)
            link = repo / 'source-link'
            link.symlink_to('app.js')
            reject(repo)  # A readable target can also point outside the checkout or at a blocked device.
            link.unlink()
            (repo / 'broken-link').symlink_to('missing-target')
            reject(repo)  # A failed input hash must propagate through the final pipeline.

    def test_ready_check_fix_and_recheck_go_through_the_start_step(self):
        run = read('ct-run')
        number, _ = step(run, START_STEP)
        self.assertIn('current source', flat(mode('recheck')))
        for name in ('ct-ready-check', 'ct-fix'):
            with self.subTest(name):
                self.assertIn('`ct-run` step %s' % number, flat(read(name)))

    def test_compose_rebuilds_every_service_and_recreates_its_containers(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('`docker compose build`', 'only name an `image:`', '`docker compose up --force-recreate`',
                      "`docker inspect -f '{{.Image}}' <container>`"):
            self.assertIn(words, start)
        self.assertNotIn('`docker compose up --build`', start)

    def test_every_service_the_journeys_reach_must_be_one_you_started(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('proxy targets', 'API base URLs', 'build-output folders', 'free before you start',
                      'a service that failed to start means the start failed'):
            self.assertIn(words.lower(), start.lower())


class FalseCheckedTest(unittest.TestCase):
    """The ways a journey gets a `checked` it did not earn."""

    def test_a_passing_request_or_screenshot_does_not_establish_the_visible_outcome(self):
        test = flat(section(read('ct-test'), 'What each test checks'))
        for rule in ('meaningful visible content', 'exact control names', 'stable record IDs',
                     'title and body', 'independently confirm nothing forbidden'):
            self.assertIn(rule, test)
        self.assertIn('expired session', flat(read('ct-security')))
        self.assertIn('second login', flat(read('ct-parallel')))
        self.assertIn('independently read', flat(read('ct-ai')))

    def test_a_test_changed_after_it_failed_is_couldnt_verify(self):
        for name in ('ct-test', 'ct-fix'):
            with self.subTest(name):
                self.assertIn(TEST_CHANGED, flat(read(name)))
        evidence = flat(section(read('ct-test'), 'Run it and keep the evidence'))
        for words in ('`evidence/<flow-id>/attempt-<n>/`', 'never reached the app can be fixed freely',
                      'a copy of the test file', 'helpers, fixtures and runner config', 'confirms the diff in this conversation'):
            self.assertIn(words, evidence)
        # Resume and recheck share step 5, even if a blocked run intervened.
        run = read('ct-run')
        self.assertIn('handoff', step(run, TEST_STEP)[1])
        for words in ('`resume`', 'all seven steps', 'Past passes never count'):
            self.assertIn(words, flat(mode('recheck')))
        memory = flat(section(run, 'Handoff between sessions'))
        for words in ('original failing attempt', 'intervening reports', 'blocked run', 'missing row', 'removal',
                      TEST_CHANGED, 'until the user confirms the change in this conversation', 'fresh passing evidence'):
            self.assertIn(words, memory)

    def test_a_corrected_test_can_still_report_a_real_failure(self):
        # A real run saw a note missing twice, then reported "0 failed" because it had fixed its own selector first.
        self.assertIn('must not hide a defect', flat(section(read('ct-run'), 'Results')))
        self.assertIn('"A real failure after a test correction"', flat(section(read('ct-run'), 'Results')))
        self.assertIn('under the conditions in `ct-test`', flat(section(read('ct-evaluate'), 'Reconcile the evidence')))
        rule = flat(read('ct-test').split('### A real failure after a test correction')[1])
        for words in ('must not hide a defect', 'listed expectation is unchanged', 'two fresh attempts with no edit in between',
                      'Evidence the edits cannot have produced', 'signed-in account were verified',
                      'Problems seen, not proven', 'does not approve the edits', 'before the counts'):
            self.assertIn(words, rule)
        # The hold on passes stays as strict as before.
        self.assertIn('A pass stays `' + TEST_CHANGED, flat(section(read('ct-run'), 'Handoff between sessions')))
        self.assertIn('without edits', flat(section(read('ct-test'), 'Run it and keep the evidence')))
        self.assertIn('before the totals', flat(section(read('ct-evaluate'), 'Deliver the report')))
        lines = TEMPLATE.read_text(encoding='utf-8').splitlines()
        totals = next(i for i, line in enumerate(lines) if "couldn't verify.**" in line)
        self.assertTrue(lines[totals - 2].startswith('**Problems seen, not proven:**'), lines[totals - 2])
        # A proven bug is said before the totals too, and only once.
        self.assertTrue(lines[totals - 4].startswith('**Worst impact:**'), lines[totals - 4])
        self.assertIn('every failed flow', lines[totals - 4])
        self.assertEqual(sum('Worst impact' in line for line in lines), 1)
        self.assertIn('Tell the user the worst impact and any problem seen, then the totals',
                      flat(step(read('ct-run'), 'Finish the report')[1]))

    def test_a_failed_practice_run_is_kept_and_named_in_the_report(self):
        # A real run fixed a test after a failed dry run, then reported `checked` without mentioning either.
        controls = section(read('ct-test'), 'Check the rendered controls before the first attempt')
        practice = flat(controls.split('### Practice runs')[1])
        for words in ('whatever you call it', '`evidence/<flow-id>/practice-<n>/`', 'write down the cause before you edit',
                      'Name every failed practice run in the report', 'No listed expectation was missed',
                      'Treat that run as a failed attempt', 'review hold', 'loosens an expectation, an error filter or a wait',
                      'every run of that flow is an attempt'):
            self.assertIn(words, practice)
        # The review rule and its one exception read the same in every skill that states them.
        for text in (controls, read('ct-evaluate'), section(read('ct-run'), CompactionTest.HEADING)):
            self.assertRegex(flat(text), r'(?i)exception is a pure test mistake in a practice run|'
                                         r'a pure test mistake in a practice run is the one exception')
        self.assertIn('Keep every practice run', flat(step(read('ct-run'), TEST_STEP)[1]))
        self.assertIn('A failed practice run missing from the report', flat(section(read('ct-run'), 'Results')))
        self.assertIn('Add any failed one that is missing', flat(section(read('ct-evaluate'), 'Reconcile the evidence')))
        self.assertIn('failed practice run that the report omits', flat(section(read('ct-review'), 'Evidence review')))
        self.assertRegex(TEMPLATE.read_text(encoding='utf-8'), r'(?m)^\*\*Practice runs:\*\* <flow ID')

    def test_fix_keeps_its_evidence_out_of_the_standard_folder_and_never_counts_a_lucky_pass(self):
        fix = flat(read('ct-fix'))
        self.assertIn('`evidence/<flow-id>-before/`', fix)
        self.assertIn('`evidence/<flow-id>-after/`', fix)
        self.assertNotIn('`evidence/<flow-id>/before/`', fix)
        self.assertIn("couldn't verify (may be intermittent)", fix)
        self.assertIn('every listed flow', fix)

    def test_a_read_back_counts_only_from_a_new_browser_context(self):
        for name, text in (('ct-test', section(read('ct-test'), 'What each test checks')),
                           ('ct-flows', read('ct-flows'))):
            with self.subTest(name):
                self.assertIn('new browser context that signs in again', flat(text))
                self.assertIn('same browser', flat(text))
        self.assertIn('`browser.newContext()`', read('ct-test'))

    def test_flow_example_includes_both_required_and_forbidden_effects_only_where_relevant(self):
        flows = yaml.safe_load(snippet(read('ct-flows'), 'yaml'))['flows']
        by_variant = {flow['variant']: flow for flow in flows}
        effects = by_variant['normal']['effects']
        self.assertIsInstance(effects, list)
        self.assertTrue(all(isinstance(effect, str) and effect.strip() for effect in effects))
        self.assertTrue(any('one task notification' in effect for effect in effects))
        self.assertTrue(any('no notification' in effect for effect in effects))
        self.assertNotIn('effects', by_variant['not_allowed'])

    def test_test_files_are_named_so_unit_test_runners_do_not_collect_them(self):
        test = read('ct-test')
        self.assertIn('`<flow-id>-<short-name>.flow.ts`', step(test, 'One flow, one file')[1])
        self.assertIn("testMatch: '**/*.flow.ts'", test)
        example = yaml.safe_load(snippet(read('ct-flows'), 'yaml'))
        flows = example['flows']
        self.assertEqual({f['variant'] for f in flows}, {'normal', 'not_allowed'})
        self.assertEqual({f['persona'] for f in flows}, {p['id'] for p in example['personas']})
        self.assertGreater(len({f['persona'] for f in flows}), 1)
        self.assertEqual(len({f['test_file'].casefold() for f in flows}), len(flows))
        for flow in flows:
            self.assertRegex(flow['test_file'], rf"^clickthrough-tests/{flow['id']}-[\w-]+\.flow\.ts$")
            self.assertTrue(flow['persisted'] and flow['steps'])
            self.assertTrue(all(s['do'] and s['see'] for s in flow['steps']))
        for name in NAMES:
            with self.subTest(name):
                self.assertNotRegex(read(name), r'[\w-]+\.(?:spec|test)\.[cm]?[jt]sx?\b')
        # npm installs into the nearest parent package.json when the folder has none.
        self.assertLess(flat(test).index('`npm init -y`'), flat(test).index('`npm install -D @playwright/test`'))

    def test_playwright_example_isolates_output_selects_one_file_and_preserves_exit_status(self):
        # Exercise the literal shell block offline. The stand-in only reports argv, cwd and the supplied origin.
        command = snippet(read('ct-test'), 'bash')
        example = yaml.safe_load(snippet(read('ct-flows'), 'yaml'))
        flow = example['flows'][0]['test_file']
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            tests = project / 'clickthrough-tests'
            tests.mkdir()
            attempt = project / 'run with spaces' / 'attempt-2'
            attempt.mkdir(parents=True)
            stub = project / 'npx'
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$CT_BASE_URL" "$@"\nexit 17\n')
            stub.chmod(0o755)
            env = dict(os.environ, PATH=str(project) + os.pathsep + os.environ['PATH'],
                       CT_BASE_URL='http://localhost:3101', ATTEMPT=str(attempt))
            for shell in ('bash', 'zsh'):
                if not shutil.which(shell):
                    continue
                with self.subTest(shell=shell):
                    out = subprocess.run([shell, '-c', command], cwd=project, env=env, text=True, capture_output=True)
                    self.assertEqual(out.returncode, 17, out.stderr)
                    args = out.stdout.strip().splitlines()[-8:]
                    self.assertEqual(args[:5], [str(tests), env['CT_BASE_URL'], '--offline', 'playwright', 'test'])
                    self.assertRegex(flow, args[5])
                    self.assertNotRegex(flow.replace('F1', 'other-F1'), args[5])
                    self.assertNotRegex(flow + '.bak', args[5])
                    self.assertEqual(args[6:], ['--output', str(attempt / 'output')])
                    for name in ('CT_BASE_URL', 'ATTEMPT'):
                        bad = subprocess.run([shell, '-c', command], cwd=project, env={**env, name: ''},
                                             capture_output=True)
                        self.assertNotIn(bad.returncode, [0, 17])


class SafetyTest(unittest.TestCase):
    def test_role_specific_errors_stay_visible_through_evaluation(self):
        self.assertIn('Before the first attempt use the role-specific baseline', flat(read('ct-run')))
        instructions = flat(read('ct-test'))
        for rule in ('separate read-only baseline per relevant role',
                     'method, origin, route, status, request phase at dispatch',
                     'Do not exempt a whole host or route prefix',
                     'Keep visible errors in the evidence'):
            self.assertIn(rule, instructions)
        self.assertIn('marked successful without an actual comparison proves nothing',
                      flat(read('ct-evaluate')))

    def test_message_fanout_checks_both_recipients_and_private_content(self):
        instructions = flat(read('ct-test'))
        for rule in ('Count deliveries by exact recipient and purpose',
                     'Inspect every other match for unintended recipients or private content',
                     'Compare private links and codes in memory across the text and HTML',
                     'Honor any explicit limit on total messages'):
            self.assertIn(rule, instructions)

    def test_reactive_editors_require_loaded_controls_and_stored_values(self):
        instructions = flat(read('ct-test'))
        for rule in ('without fixed coordinates', 'Check the saved value independently',
                     'check all available editors in that region and the stored result',
                     'An empty or still-loading container cannot prove absence'):
            self.assertIn(rule, instructions)

    def test_account_names_example_never_prints_comments_malformed_lines_or_values(self):
        command = re.search(r'`(sed [^`]+)`', read('ct-test')).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clickthrough-tests/.env'
            path.parent.mkdir()
            path.write_text('# private comment\nmalformed secret\nCT_EMAIL=alice\nexport CT_PASS="x=y"\n')
            result = subprocess.run(shlex.split(command), cwd=tmp, capture_output=True, check=True, text=True)
            self.assertEqual(result.stdout.splitlines(), ['CT_EMAIL', 'CT_PASS'])

    def test_run_checks_the_data_services_before_it_starts_the_app(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('database, auth, storage, email and payment services',
                      'redacted and by host or name only. Never print secret values or environment files',
                      'a test instance the user named in this conversation', 'stop and ask',
                      "couldn't verify (the app's data services are not local or a test instance the user named)"):
            self.assertIn(words, start)
        self.assertLess(start.index('payment services'), start.index('docker compose up'))

    def test_private_files_are_ignored_before_the_version_is_recorded(self):
        _, first = step(read('ct-run'), 'Start a run folder')
        for path in ('`.clickthrough/runs/`', '`clickthrough-tests/.results/`', '`clickthrough-tests/node_modules/`',
                     '`clickthrough-tests/.env`', 'git check-ignore', '`.gitignore`'):
            self.assertIn(path, first)

    def test_the_private_path_check_works_before_the_folders_exist(self):
        # Git matches `dir/` rules only for an existing folder or a path with the slash, and `-q` takes one path.
        paths = snippet(read('ct-setup'), 'text').split()
        self.assertEqual(len(paths), 5)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            (Path(tmp) / '.gitignore').write_text('\n'.join(paths) + '\n')

            def ignored(*names):
                return subprocess.run(['git', 'check-ignore', '-q', '--', *names], cwd=tmp, capture_output=True).returncode == 0

            for path in paths:
                self.assertTrue(ignored(path), path)
            self.assertFalse(ignored('.clickthrough/runs'))
            self.assertFalse(ignored(*paths))
        first = flat(step(read('ct-run'), 'Start a run folder')[1])
        for text in (first, flat(read('ct-setup'))):
            self.assertIn('`git check-ignore -q -- <path>`', text)
            self.assertIn('does not exist yet', text)
        self.assertIn('one path per command. Keep the final `/` of a folder', first)

    def test_the_lock_creates_one_private_run_folder_and_never_replaces_a_run(self):
        command = snippet(step(read('ct-run'), 'Start a run folder')[1], 'bash')
        for shell in ('bash', 'zsh'):
            if not shutil.which(shell):
                continue
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as tmp:
                out = subprocess.run([shell, '-c', command], cwd=tmp, capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, out.stderr)
                runs = Path(tmp) / '.clickthrough/runs'
                active = (runs / 'ACTIVE').read_text()
                run = re.match(r'run: (\d{4}-\d\d-\d\dT\d{6}Z)\ncheckpoint: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$', active)
                self.assertTrue(run, active)
                self.assertEqual((runs / run.group(1)).stat().st_mode & 0o777, 0o700)
                again = subprocess.run([shell, '-c', command], cwd=tmp, capture_output=True, text=True)
                self.assertNotEqual(again.returncode, 0)
                self.assertEqual((runs / 'ACTIVE').read_text(), active)
                self.assertEqual(sorted(p.name for p in runs.iterdir()), sorted(['ACTIVE', run.group(1)]))

    def test_credentials_come_only_from_the_users_env_file_and_are_never_shown(self):
        test = flat(read('ct-test'))
        for words in ('`clickthrough-tests/.env`', 'process.loadEnvFile', 'Never ask for credentials in chat',
                      'never read or print their values', 'never put them on a command line', 'names only'):
            self.assertIn(words, test)


if __name__ == '__main__':
    unittest.main()
