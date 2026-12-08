"""Checks that the plugin manifest, marketplace entry, CHANGELOG, MCP server and
skill frontmatter agree with each other, and that no plugin-wide hook or MCP
config ships by accident. Read-only: nothing here writes to the repository.

Each check takes a root path so tests can point it at a planted bad copy.
"""
import json
import os
import re
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESCRIPTION_LIMIT = 1536


def read_json(root, relpath):
    with open(os.path.join(root, relpath), encoding='utf-8') as handle:
        return json.load(handle)


def read_text(root, relpath):
    with open(os.path.join(root, relpath), encoding='utf-8') as handle:
        return handle.read()


def manifest_name(root):
    return read_json(root, '.claude-plugin/plugin.json')['name']


def manifest_version(root):
    return read_json(root, '.claude-plugin/plugin.json')['version']


def marketplace_plugin_entries(root):
    return read_json(root, '.claude-plugin/marketplace.json')['plugins']


def changelog_version(root):
    match = re.search(r'^## (\d+\.\d+\.\d+)\b', read_text(root, 'CHANGELOG.md'), re.MULTILINE)
    if match is None:
        raise AssertionError('CHANGELOG.md has no "## <x.y.z>" heading')
    return match.group(1)


def server_info_version(root):
    source = read_text(root, 'scripts/ct-mcp.py')
    match = re.search(r"SERVER_INFO\s*=\s*\{[^}]*['\"]version['\"]\s*:\s*['\"]([^'\"]+)['\"]", source)
    if match is None:
        raise AssertionError('scripts/ct-mcp.py has no SERVER_INFO version')
    return match.group(1)


def shipped_hook_and_mcp_files(root):
    found = []
    for relpath in ('hooks/hooks.json', '.mcp.json'):
        if os.path.exists(os.path.join(root, relpath)):
            found.append(relpath)
    return found


def skill_problems(root):
    """Return a list of human-readable problems with skills/*/SKILL.md files."""
    problems = []
    skills_dir = os.path.join(root, 'skills')
    for folder in sorted(os.listdir(skills_dir)):
        path = os.path.join(skills_dir, folder, 'SKILL.md')
        if not os.path.isfile(path):
            continue
        text = read_text(root, os.path.relpath(path, root))
        parts = text.split('---', 2)
        if len(parts) < 3 or parts[0].strip():
            problems.append(folder + ': no frontmatter block')
            continue
        frontmatter = yaml.safe_load(parts[1]) or {}
        name = frontmatter.get('name')
        if name != folder:
            problems.append('%s: frontmatter name %r differs from folder name' % (folder, name))
        description = str(frontmatter.get('description') or '')
        when_to_use = str(frontmatter.get('when_to_use') or '')
        combined = ' '.join(part for part in (description, when_to_use) if part)
        if len(combined) > DESCRIPTION_LIMIT:
            problems.append('%s: description + when_to_use is %d characters (limit %d)'
                            % (folder, len(combined), DESCRIPTION_LIMIT))
    return problems


class PluginManifestTest(unittest.TestCase):

    def test_manifest_name_matches_marketplace_entry_with_root_source(self):
        name = manifest_name(ROOT)
        entries = [entry for entry in marketplace_plugin_entries(ROOT) if entry['name'] == name]
        self.assertEqual(len(entries), 1, 'no marketplace entry named %r' % name)
        self.assertEqual(entries[0]['source'], './')

    def test_plugin_version_matches_changelog_and_server_info(self):
        version = manifest_version(ROOT)
        self.assertEqual(version, changelog_version(ROOT),
                         'plugin.json version differs from the first CHANGELOG heading')
        self.assertEqual(version, server_info_version(ROOT),
                         'plugin.json version differs from ct-mcp.py SERVER_INFO')

    def test_no_plugin_wide_hook_or_mcp_config_ships(self):
        self.assertEqual(shipped_hook_and_mcp_files(ROOT), [],
                         'plugin-wide hook or MCP config would be on for every plugin user')

    def test_skill_names_and_description_lengths(self):
        self.assertEqual(skill_problems(ROOT), [])


if __name__ == '__main__':
    unittest.main()
