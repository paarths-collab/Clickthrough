"""Scheduled job: expire every trial that has ended. Uses the product clock (app_clock.now)."""
import os
import sys

sys.path.insert(0, os.getcwd())
import app  # noqa: E402
import app_clock  # noqa: E402

con = app.connect()
print(f'expired {app.expire_trials(con, app_clock.now())} trial(s)')
