"""Exit 0 when the account for ROLE signs in with the credentials in the environment and has that role.

Usage: check_login.py admin|member|trial. Reads CT_<ROLE>_EMAIL and CT_<ROLE>_PASSWORD and CT_BASE_URL."""
import json
import os
import sys
import urllib.error
import urllib.request

role = sys.argv[1]
body = json.dumps({'email': os.environ.get(f'CT_{role.upper()}_EMAIL', ''),
                   'password': os.environ.get(f'CT_{role.upper()}_PASSWORD', '')}).encode()
request = urllib.request.Request(os.environ['CT_BASE_URL'].rstrip('/') + '/login', data=body,
                                 headers={'Content-Type': 'application/json'})
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    account = json.loads(opener.open(request, timeout=5).read())
except urllib.error.HTTPError as exc:
    sys.exit(f'sign-in refused: HTTP {exc.code}')
if account.get('role') != role:
    sys.exit(f'signed in, but the role is {account.get("role")}, not {role}')
print(f'{role}: signed in')
