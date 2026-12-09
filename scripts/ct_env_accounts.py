"""ct-env.py accounts: test values for each persona's sign-in variables, and a per-role sign-in check.

  accounts init   fill the git-ignored clickthrough-tests/stack/env.test with generated test values for the
                  persona variables that have none. Values are never printed.
  accounts check  run run.accounts[<persona id>] against the running stack, then again with a wrong password;
                  the second run must fail.

This is a stack-level check: the account exists after seed or reset and its password works. It is not
user-flow evidence (configured browser `sessions` and flow tests are), and it says nothing about whether
a role's permissions are right.
"""
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from ct_env_run import Refusal, argv_of, now_text, refused, run_command, scrubbed_tail, write_json

COMMANDS = ('accounts',)
PASSWORD_NAME = re.compile(r'[A-Za-z0-9_]*_(?:PASSWORD|PASSPHRASE)')
LOGIN_NAME = re.compile(r'[A-Za-z0-9_]*_(?:EMAIL|USERNAME)')
DOMAIN = re.compile(r'(?i)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+')
ASSIGNMENT = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$')
EMPTY_VALUE = re.compile(r'\s*(?:\'\'|""|)\s*(?:#.*)?')
DEFAULT_FILE = 'clickthrough-tests/stack/env.test'
CHECK_TIMEOUT = 60


def register(subs):
    p = subs.add_parser('accounts', help='generate test values for persona variables; check each role can sign in')
    p.add_argument('verb', choices=('init', 'check'))
    p.add_argument('--file', default=DEFAULT_FILE, help=f'init: the git-ignored file to fill (default {DEFAULT_FILE})')
    p.add_argument('--email-domain', default='example.com',
                   help='init: domain for generated addresses (default example.com, which has no real mailbox)')
    p.add_argument('--persona', help='check: only this persona id')
    p.add_argument('--require-all', action='store_true', help='check: exit 1 when a persona has no run.accounts command')


def mode(args):
    return 'no-stack' if args.verb == 'init' else 'lock'


def handle(env, root, stack, args):
    try:
        return init(env, root, args) if args.verb == 'init' else check(env, stack, args)
    except Refusal as exc:
        return refused(exc)


# ---- init ---------------------------------------------------------------------------

def existing_names(path):
    """(lines, names whose last assignment has a value, {name: line index} for names whose last assignment is
    empty, such as NAME= or NAME=''). The last one counts because it is the one loading the file leaves set."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return [], set(), {}
    lines = text.splitlines()
    last = {}
    for index, match in enumerate(map(ASSIGNMENT.match, lines)):
        if match:
            last[match.group(1)] = (index, bool(EMPTY_VALUE.fullmatch(match.group(2))))
    return (lines, {name for name, (_, empty) in last.items() if not empty},
            {name: index for name, (index, empty) in last.items() if empty})


def git_ignored(root, rel):
    inside = subprocess.run(['git', '-C', str(root), 'rev-parse', '--is-inside-work-tree'], capture_output=True)
    if inside.returncode != 0:
        raise Refusal('not a Git repository: accounts init cannot tell whether the file would be committed, so it '
                      'writes nothing')
    return subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', '--', rel], capture_output=True).returncode == 0


def init_values(env, root, target, rel, domain):
    """{name: 'generated' | 'kept' | 'set in this shell' | 'not generated'} and the lines to write. A name the
    file assigns an empty value counts as having none; its line is replaced in place."""
    path = (root / rel)
    if Path(rel).is_absolute() or not path.resolve().parent.is_relative_to(root.resolve()):
        raise Refusal('--file must be a path inside the project')
    if not DOMAIN.fullmatch(domain):
        raise Refusal('--email-domain must be a domain name such as example.com')
    if not git_ignored(root, rel):
        raise Refusal(f'{rel} is not git-ignored. Add the line "{rel}" to .gitignore first: test values must never '
                      'be committed')
    if path.is_symlink():
        raise Refusal(f'{rel} is a symbolic link; accounts init writes only a regular file')
    lines, present, empty = existing_names(path)
    registry = env.read_registry(root)
    status, new = {}, []
    for persona, names in env.persona_names(registry, target):
        pid = re.sub(r'[^a-z0-9-]+', '-', str(persona.get('id') or 'user').lower()).strip('-') or 'user'
        for name in names:
            if name in status:
                continue
            note = ' (it was empty in the file)' if name in empty else ''
            if name in present:
                status[name] = 'kept'
                continue
            if env.var_state(name) == 'set':
                status[name] = 'set in this shell; not written' + (
                    '. The file sets it empty, so loading the file clears it' if name in empty else '')
                continue
            if PASSWORD_NAME.fullmatch(name):
                line = f"export {name}='{secrets.token_urlsafe(18)}'"
            elif LOGIN_NAME.fullmatch(name):
                line = f"export {name}='{pid}-{secrets.token_hex(3)}@{domain}'"
            else:
                status[name] = ('not generated: not a sign-in name or password; if the product issues it, have the seed '
                                'write it') + (' (it is empty in the file)' if name in empty else '')
                continue
            status[name] = 'generated' + note
            if name in empty:
                lines[empty[name]] = line
            else:
                new.append(line)
    written = sum(state.startswith('generated') for state in status.values())
    return path, lines, new, status, written


def init(env, root, args):
    path, lines, new, status, written = init_values(env, root, args.target, args.file, args.email_domain)
    if not status:
        env.say('no persona names a variable; nothing to generate')
        return 0
    if written:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write('\n'.join(lines + new) + '\n')
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    env.say('Variable NAMES only; values are never printed.')
    for name, state in status.items():
        env.say(f'  {name}: {state}')
    if written:
        env.say(f'wrote {written} value(s) to {args.file} (mode 0600, git-ignored)')
    env.say(f'Load it before seed and check: . {args.file}')
    env.say('The seed must create these accounts through the product\'s own sign-up or model code. Addresses at '
            f'{args.email_domain} have no real mailbox; the stack should still send mail to a local catcher.')
    return 0


# ---- check --------------------------------------------------------------------------

def declared_accounts(env, stack):
    value = stack.run.get('accounts')
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise env.EnvError('run.accounts must map persona ids to argument arrays')
    return {str(k): argv_of(env, v, f'run.accounts.{k}') for k, v in value.items()}


def check_accounts(env, stack, only=None):
    """{persona id: result} for every persona. Assumes the caller holds the target's lock."""
    declared = declared_accounts(env, stack)
    personas = env.persona_names(stack.registry, stack.name)
    ids = [str(p.get('id')) for p, _ in personas]
    unknown = sorted(set(declared) - set(ids))
    if unknown:
        raise env.EnvError('run.accounts names ' + ', '.join(unknown) + ', which is not a persona id in flows.yaml')
    if only is not None and only not in ids:
        raise Refusal(f'no persona {only}; personas: ' + ', '.join(ids))
    stack.check_destinations()
    passed = [n for n in stack.run.get('env') or [] if isinstance(n, str)]
    results = {}
    for persona, names in personas:
        pid = str(persona.get('id'))
        if only is not None and pid != only:
            continue
        if pid not in declared:
            results[pid] = {'signs_in': 'not declared', 'wrong_password_refused': 'not run'}
            continue
        if not env.SAFE.fullmatch(pid):
            raise env.EnvError(f'persona id {pid!r} must be letters, digits, _ or - to have a run.accounts check')
        unset = [n for n in names if env.var_state(n) != 'set']
        if unset:
            results[pid] = {'signs_in': 'cannot tell', 'wrong_password_refused': 'not run',
                            'reason': 'not set in this shell: ' + ', '.join(unset)}
            continue
        code, log = run_command(env, stack, f'account-{pid}', declared[pid], {'CT_PERSONA': pid}, CHECK_TIMEOUT)
        result = {'signs_in': 'cannot tell' if code is None else ('yes' if code == 0 else 'no'), 'exit': code,
                  'wrong_password_refused': 'not run', 'log': stack.rel(log)}
        if code is None:
            result['reason'] = f'the check exceeded {CHECK_TIMEOUT}s and was stopped'
        elif code:
            result['tail'] = scrubbed_tail(env, stack, log)
        passwords = [n for n in names if PASSWORD_NAME.fullmatch(n) and n in passed]
        if result['signs_in'] == 'yes' and passwords:
            wrong = {n: secrets.token_urlsafe(18) for n in passwords}
            code2, log2 = run_command(env, stack, f'account-{pid}-wrong-password', declared[pid],
                                      {'CT_PERSONA': pid, **wrong}, CHECK_TIMEOUT)
            result['wrong_password_refused'] = 'cannot tell' if code2 is None else ('yes' if code2 else 'no')
            result['wrong_password_log'] = stack.rel(log2)
        elif result['signs_in'] == 'yes':
            result['reason'] = ('no password variable (a name ending _PASSWORD or _PASSPHRASE in run.env) for this '
                                'persona, so the check was not run with a wrong password')
        results[pid] = result
    return results


def failed(result):
    return result['signs_in'] in ('no', 'cannot tell') or result['wrong_password_refused'] in ('no', 'cannot tell')


def check(env, stack, args):
    results = check_accounts(env, stack, args.persona)
    write_json(stack.dir / f'{stack.name}-accounts.json', {'target': stack.name, 'at': now_text(), 'personas': results})
    for pid, r in results.items():
        env.say(f'{pid}: signs_in {r["signs_in"]}, wrong_password_refused {r["wrong_password_refused"]}'
                + (f' (log: {r["log"]})' if r.get('log') else ''))
        if r.get('reason'):
            env.say('    ' + r['reason'])
        if r['wrong_password_refused'] == 'no':
            env.say('    the check passed with a wrong password: it does not depend on the password in the environment. '
                    'It does not sign in, or it reads the value from somewhere else (for example by loading env.test itself)')
        elif r['signs_in'] == 'yes' and r['wrong_password_refused'] == 'not run':
            env.say('    signs_in: yes alone is the weaker result')
        if r.get('tail'):
            env.say('    ' + r['tail'].replace('\n', '\n    '))
    env.say('This is a stack-level check (the account exists and its password works). It is not user-flow evidence '
            'and does not show that a role\'s permissions are right.')
    bad = [pid for pid, r in results.items() if r['signs_in'] != 'not declared' and failed(r)]
    missing = [pid for pid, r in results.items() if r['signs_in'] == 'not declared']
    if missing:
        env.say('no run.accounts command for: ' + ', '.join(missing))
    return 1 if bad or (args.require_all and missing) else 0
