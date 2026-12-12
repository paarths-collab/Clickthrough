"""The ct_resume tool says what ct.py resume returns: untrusted passes are work to do."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
WORDS = ('stale', 'missing', 'unverified', 'untrusted_passes', 'next_flows')


def server():
    spec = importlib.util.spec_from_file_location('ct_mcp', ROOT / 'scripts/ct-mcp.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ResumeWordingTest(unittest.TestCase):
    def test_tool_description_names_untrusted_passes(self):
        description = server().TOOLS['ct_resume'][2]
        for word in WORDS:
            self.assertIn(word, description)

    def test_server_instructions_mention_them(self):
        instructions = server().INSTRUCTIONS
        for word in WORDS[:3]:
            self.assertIn(word, instructions)

    def test_docs_row_names_untrusted_passes(self):
        row = next(line for line in (ROOT / 'docs/mcp.md').read_text().splitlines() if line.startswith('| `ct_resume`'))
        for word in WORDS:
            self.assertIn(word, row)

    def test_docs_say_ready_is_true_for_a_ready_with_a_note(self):
        qualified = 'READY (1 lower-priority flow failing: F2)'
        self.assertTrue(server().is_ready_verdict(qualified))
        note = next(part for part in (ROOT / 'docs/mcp.md').read_text().split('\n- ') if part.startswith('`ready` is true'))
        self.assertNotIn('exactly', note)
        self.assertIn('parenthesised note', ' '.join(note.split()))


if __name__ == '__main__':
    unittest.main()
