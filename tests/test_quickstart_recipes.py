import copy
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('quick', ROOT / 'scripts/ct_quick.py')
quick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick)

DEFAULTS = {'version': 1, 'base_url': 'http://127.0.0.1:4318', 'start': ['python3', 'app.py']}
REQUIRED_ACTIONS = {'reload', 'back', 'clear_cookies', 'save_cookies', 'restore_cookies', 'denied', 'delay_request',
                    'error_response', 'submit_twice', 'press', 'focused', 'upload', 'fits'}
# read_config rejects unknown fields only on the actions in quick.STEP_FIELDS and quick.FAULT_FIELDS. For the other
# actions these are the fields run_step reads; a recipe with any other field there would be silently ignored.
PLAIN_FIELDS = {'goto': {'path'}, 'reload': set(), 'fill': {'selector', 'value', 'value_env'}, 'click': {'selector'},
                'text': {'selector', 'value'}, 'count': {'selector', 'value'}, 'usable': {'selector'}}


def unknown_fields(step):
    known = {**PLAIN_FIELDS, **quick.STEP_FIELDS, **quick.FAULT_FIELDS}.get(step['action'], set())
    return set(step) - {'action', 'actor', *quick.ID_FIELDS} - known


def recipes():
    """(title, JSON text) for each json block between the '## Bad-day recipes' heading and the next '## ' heading."""
    text = (ROOT / 'docs/quickstart.md').read_text()
    start = text.index('\n## Bad-day recipes\n')
    end = text.find('\n## ', start + 1)
    section = text[start:end if end != -1 else len(text)]
    found = []
    title = ''
    for part in re.split(r'^(### .*)$', section, flags=re.M)[1:]:
        if part.startswith('### '):
            title = part[4:].strip()
        else:
            found += [(title, block) for block in re.findall(r'```json\n(.*?)```', part, flags=re.S)]
    return found


def wrap(block):
    """A flow object, or a partial configuration with a flows list, as a complete configuration."""
    data = json.loads(block)
    if 'flows' in data:
        return {**DEFAULTS, **data}
    return {**DEFAULTS, 'flows': [data]}


def check(config):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'clickthrough.json'
        path.write_text(json.dumps(config))
        return quick.read_config(path)


class QuickstartRecipeTests(unittest.TestCase):
    def test_quickstart_recipes_are_valid_configs(self):
        found = recipes()
        self.assertEqual(len(found), 12)
        actions, isolation, viewports = set(), False, False
        for title, block in found:
            with self.subTest(recipe=title):
                config = wrap(block)
                try:
                    check(config)
                except ValueError as error:
                    self.fail(f'recipe "{title}" is not a valid configuration: {error}')
                steps = [s for flow in config['flows'] for s in flow['steps']]
                steps += [s for session in config.get('sessions', {}).values() for s in session['steps']]
                for step in steps:
                    self.assertFalse(unknown_fields(step), f'recipe "{title}": {step}')
                for flow in config['flows']:
                    actions |= {step['action'] for step in flow['steps']}
                    viewports = viewports or 'viewports' in flow
                isolation = isolation or 'isolation' in config
        self.assertFalse(REQUIRED_ACTIONS - actions, f'recipes do not use: {sorted(REQUIRED_ACTIONS - actions)}')
        self.assertTrue(isolation, 'no recipe sets isolation')
        self.assertTrue(viewports, 'no recipe uses viewports')

    def test_recipe_check_rejects_invalid_steps(self):
        by_title = dict(recipes())
        title = next(iter(by_title))
        config = wrap(by_title[title])
        check(config)
        unknown = copy.deepcopy(config)
        unknown['flows'][0]['steps'][0]['action'] = 'hover_and_hope'
        with self.assertRaises(ValueError, msg=title):
            check(unknown)
        # Only actions with a declared field list reject extra fields, so use one such step from the recipes.
        keyboard = wrap(by_title['Keyboard only'])
        check(keyboard)
        step = next(s for s in keyboard['flows'][0]['steps'] if s['action'] == 'press')
        step['unexpected_field'] = True
        with self.assertRaises(ValueError, msg='Keyboard only'):
            check(keyboard)
        # A misspelled field on a step read_config does not police is caught by the recipe test itself.
        self.assertEqual(unknown_fields({'action': 'text', 'selector': 'h1', 'valeu': 'x'}), {'valeu'})
        self.assertEqual(unknown_fields({'action': 'text', 'selector': 'h1', 'value': 'x'}), set())


if __name__ == '__main__':
    unittest.main()
