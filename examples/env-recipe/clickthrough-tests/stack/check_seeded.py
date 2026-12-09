"""Exit 0 only when the data is in the seeded state: one account per role, no trial expired, the seed notes only."""
import os
import sqlite3
import sys

db = os.path.join('data', 'app.db')
if not os.path.exists(db):
    sys.exit('no data/app.db')
con = sqlite3.connect(db)
roles = sorted(r for (r,) in con.execute('select role from users'))
expired = con.execute('select count(*) from users where expired = 1').fetchone()[0]
notes = [tuple(r) for r in con.execute('select owner, body from notes order by id')]
problems = []
if roles != ['admin', 'member', 'trial']:
    problems.append(f'roles are {roles}')
if expired:
    problems.append(f'{expired} account(s) expired')
if notes != [('admin', 'Welcome note'), ('member', 'First note')]:
    problems.append(f'{len(notes)} note(s), not the seed notes')
if problems:
    sys.exit('not seeded: ' + '; '.join(problems))
print('seeded')
