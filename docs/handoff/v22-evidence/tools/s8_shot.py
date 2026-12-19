"""Open a graph page from file:// in Chromium, run a scenario, save screenshots, report console errors."""
import json, sys
from playwright.sync_api import sync_playwright
page_path, out_prefix, scenario = sys.argv[1], sys.argv[2], sys.argv[3]
errors = []
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={'width': 1500, 'height': 950}, device_scale_factor=2)
    pg.on('console', lambda m: errors.append(m.type + ': ' + m.text) if m.type in ('error', 'warning') else None)
    pg.on('pageerror', lambda e: errors.append('pageerror: ' + str(e)))
    pg.goto('file://' + page_path)
    pg.wait_for_timeout(300)
    def snap(name):
        pg.screenshot(path=out_prefix + name + '.png', full_page=True)
    for step in json.loads(scenario):
        kind = step[0]
        if kind == 'snap': snap(step[1])
        elif kind == 'click': pg.click(step[1])
        elif kind == 'fill': pg.fill(step[1], step[2])
        elif kind == 'select': pg.select_option(step[1], step[2])
        elif kind == 'key': pg.keyboard.press(step[1])
        elif kind == 'wait': pg.wait_for_timeout(step[1])
        elif kind == 'eval': print(json.dumps(pg.evaluate(step[1])))
    b.close()
print(json.dumps({'errors': errors}))
