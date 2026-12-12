"""Move the product's test clock seam to $CT_CLOCK_TO (ISO 8601 with an offset), or back to real time when it
is `real`. Writes data/test-clock.json, which app_clock.now reads only when CT_TEST_CLOCK=1."""
from datetime import datetime, timezone
import json
import os

seam = os.path.join('data', 'test-clock.json')
value = os.environ['CT_CLOCK_TO']
if value == 'real':
    if os.path.exists(seam):
        os.remove(seam)
else:
    target = datetime.fromisoformat(value.replace('Z', '+00:00'))
    os.makedirs('data', exist_ok=True)
    with open(seam, 'w') as stream:
        json.dump({'offset_s': (target - datetime.now(timezone.utc)).total_seconds()}, stream)
print('clock seam set to', value)
