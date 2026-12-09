"""The product's one place to ask for the time.

Test seam: only when CT_TEST_CLOCK=1 is in the environment does it add the offset stored in
data/test-clock.json (written by clickthrough-tests/stack/set_time.py). Production never sets the flag, so
the seam and the /__ct/now endpoint do not exist there.
"""
from datetime import datetime, timedelta, timezone
import json
import os

SEAM_FILE = os.path.join('data', 'test-clock.json')


def test_clock_enabled():
    return os.environ.get('CT_TEST_CLOCK') == '1'


def now():
    real = datetime.now(timezone.utc)
    if not test_clock_enabled():
        return real
    try:
        with open(SEAM_FILE) as stream:
            offset = float(json.load(stream)['offset_s'])
    except (OSError, ValueError, KeyError, TypeError):
        offset = 0.0
    return real + timedelta(seconds=offset)
