"""Seed the test data through the product's own sign-up code (app.create_user), so passwords are hashed the
way the product hashes them. One account per role, fixed notes. Values come from the environment
(clickthrough-tests/stack/env.test, made by `ct-env.py accounts init`)."""
import os
import sys

sys.path.insert(0, os.getcwd())
import app  # noqa: E402

ACCOUNTS = [('CT_ADMIN', 'admin', None), ('CT_MEMBER', 'member', None), ('CT_TRIAL', 'trial', 14)]
NOTES = [('admin', 'Welcome note'), ('member', 'First note')]


def seed():
    missing = [p + s for p, _, _ in ACCOUNTS for s in ('_EMAIL', '_PASSWORD') if not os.environ.get(p + s)]
    if missing:
        sys.exit('not set: ' + ', '.join(missing) + ' (load clickthrough-tests/stack/env.test)')
    if os.path.exists(app.DB):
        os.remove(app.DB)
    con = app.connect()
    for prefix, role, trial_days in ACCOUNTS:
        app.create_user(con, os.environ[prefix + '_EMAIL'], os.environ[prefix + '_PASSWORD'], role, trial_days)
    con.executemany('insert into notes (owner, body) values (?, ?)', NOTES)
    con.commit()
    con.close()


if __name__ == '__main__':
    seed()
