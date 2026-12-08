#!/usr/bin/env python3
"""Flag changes to reviewed test/policy paths relative to a trusted Git revision."""
import argparse
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True, help='trusted commit, typically the PR base SHA')
    parser.add_argument('--path', action='append', required=True, help='protected repository-relative path')
    args = parser.parse_args()
    base = subprocess.run(['git', 'rev-parse', '--verify', args.base + '^{commit}'], text=True, capture_output=True, check=True).stdout.strip()
    if any(p.startswith(('/', '-')) or '..' in p.split('/') for p in args.path):
        parser.error('protected paths must be repository-relative')
    changed = subprocess.run(['git', 'diff', '--name-status', base, '--', *args.path], text=True, capture_output=True, check=True).stdout
    if changed:
        print('Protected tests or policy changed. Independent review required; do not waive automatically.\n' + changed)
        return 1
    print('Protected paths match the trusted base revision.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        sys.exit('Cannot verify protected paths: ' + exc.stderr)
