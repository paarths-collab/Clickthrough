"""examples/multi-user: access removed by an admin mid-journey (audit item 30), at the HTTP level, no browser.

The browser journey F006 (examples/multi-user/*.json) is run by examples/multi-user/verify_demo.py; this module
checks the app behaviour that journey depends on and the shape of the journey itself."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / 'examples/multi-user/app.py'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Actor:
    """One person with their own cookie, as one browser context would be."""

    def __init__(self, base):
        self.base, self.cookie = base, None
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, path, method='GET', data=None, kind=None):
        headers = {'Cookie': self.cookie} if self.cookie else {}
        if kind:
            headers['Content-Type'] = kind
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            response = self.opener.open(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        cookie = response.headers.get('Set-Cookie')
        if cookie and cookie.startswith('sid=') and 'Max-Age=0' not in cookie:
            self.cookie = cookie.split(';')[0]
        return response.status, response.read().decode()

    def sign_in(self, name):
        status, _ = self.request(f'/login?as={name}')
        assert status == 302 and self.cookie, (name, status)

    def revoke(self, name):
        return self.request('/admin/revoke', 'POST', f'name={name}'.encode(), 'application/x-www-form-urlencoded')[0]

    def put_note(self, number, text):
        body = json.dumps({'text': text, 'version': 1}).encode()
        return self.request(f'/api/notes/{number}', 'PUT', body, 'application/json')[0]


class RevokedRoleTests(unittest.TestCase):
    def start(self, fixed):
        port = free_port()
        command = [sys.executable, str(APP)] + (['--fixed'] if fixed else [])
        process = subprocess.Popen(command, env={'PATH': '/usr/bin:/bin', 'CT_DEMO_PORT': str(port)},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.terminate)
        base = f'http://127.0.0.1:{port}'
        for _ in range(100):
            try:
                urllib.request.urlopen(base + '/health', timeout=1)
                return base
            except OSError:
                time.sleep(0.05)
        self.fail('the demo app did not start')

    def revoke_erin_mid_journey(self, fixed):
        base = self.start(fixed)
        erin, dana = Actor(base), Actor(base)
        erin.sign_in('erin')
        status, body = erin.request('/notes/4')
        self.assertEqual(status, 200)
        self.assertIn('Q3 budget', body)
        dana.sign_in('dana')
        self.assertIn('id="revoke-erin"', dana.request('/admin')[1])
        self.assertEqual(dana.revoke('erin'), 303)
        self.assertIn("Removed erin's access", dana.request('/admin?removed=erin')[1])
        return base, erin, dana

    def test_fixed_refuses_the_next_request_of_a_live_session_whose_access_was_removed(self):
        base, erin, dana = self.revoke_erin_mid_journey(fixed=True)
        status, body = erin.request('/notes/4')
        self.assertEqual(status, 403)
        self.assertNotIn('Q3 budget', body)
        self.assertEqual(erin.request('/')[0], 403)
        self.assertEqual(erin.put_note(4, 'changed after removal'), 403)
        self.assertIn('Q3 budget: draft', dana.request('/notes/4')[1])   # the refused write changed nothing

    def test_broken_keeps_serving_the_live_session_but_refuses_a_new_sign_in(self):
        base, erin, dana = self.revoke_erin_mid_journey(fixed=False)
        status, body = erin.request('/notes/4')
        self.assertEqual(status, 200)             # the seeded defect: the role copied at sign-in is trusted
        self.assertIn('Q3 budget', body)
        again = Actor(base)
        again.sign_in('erin')                     # a new session gets the current role, in both variants
        self.assertEqual(again.request('/notes/4')[0], 403)

    def test_only_an_admin_of_the_same_team_can_remove_access(self):
        for fixed in (False, True):
            with self.subTest(fixed=fixed):
                base = self.start(fixed)
                carol, bob, erin = Actor(base), Actor(base), Actor(base)
                carol.sign_in('carol')
                bob.sign_in('bob')
                self.assertEqual(carol.request('/admin')[0], 403)
                self.assertEqual(carol.revoke('erin'), 403)
                self.assertEqual(bob.revoke('erin'), 403)
                erin.sign_in('erin')
                self.assertEqual(erin.request('/notes/4')[0], 200)

    def test_journey_f006_removes_access_then_expects_a_real_denial(self):
        """Both variants run the same F006: dana removes erin's access, then erin's next request must be a 403
        whose page does not contain the note."""
        for variant in ('broken', 'fixed'):
            with self.subTest(variant=variant):
                flows = {f['id']: f for f in json.loads((ROOT / f'examples/multi-user/{variant}.json').read_text())['flows']}
                steps = flows['F006']['steps']
                revoke = next(i for i, s in enumerate(steps) if s.get('selector') == '#revoke-erin')
                self.assertEqual(steps[revoke]['actor'], 'dana')
                denial = steps[revoke + 2]
                self.assertEqual(steps[revoke + 1]['actor'], 'dana')   # the removal is confirmed first
                self.assertEqual((denial['actor'], denial['action'], denial['status']), ('erin', 'denied', 403))
                self.assertEqual(denial['absent_text'], 'Q3 budget')
                self.assertTrue(any(s['actor'] == 'erin' and s['action'] == 'text' for s in steps[:revoke]))


if __name__ == '__main__':
    unittest.main()
