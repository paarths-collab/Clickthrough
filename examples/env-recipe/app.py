"""A small product for the env-recipe example: accounts with roles, a trial that expires, and notes.

Run: python3 app.py PORT. Data lives in data/app.db (SQLite). Standard library only.
"""
from datetime import timedelta
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import sqlite3
import sys

import app_clock

DB = os.path.join('data', 'app.db')
SCHEMA = '''
create table if not exists users (email text primary key, role text not null, salt text not null,
                                  hash text not null, trial_ends text, expired integer not null default 0);
create table if not exists notes (id integer primary key, owner text not null, body text not null);
'''


def connect():
    os.makedirs('data', exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    return con


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100_000).hex()


def create_user(con, email, password, role, trial_days=None):
    """The product's sign-up: validates, hashes the password and sets a trial end from the product clock."""
    if '@' not in email or len(password) < 8 or role not in ('admin', 'member', 'trial'):
        raise ValueError('invalid account')
    salt = secrets.token_hex(8)
    ends = (app_clock.now() + timedelta(days=trial_days)).isoformat() if trial_days else None
    con.execute('insert into users (email, role, salt, hash, trial_ends) values (?, ?, ?, ?, ?)',
                (email, role, salt, password_hash(password, salt), ends))


def sign_in(con, email, password):
    row = con.execute('select role, salt, hash, expired from users where email = ?', (email,)).fetchone()
    if not row or not secrets.compare_digest(password_hash(password, row[1]), row[2]):
        return None
    return {'role': row[0], 'trial_expired': bool(row[3])}


def expire_trials(con, now):
    """The scheduled job's work: every trial that ended by `now` is expired."""
    cur = con.execute('update users set expired = 1 where trial_ends is not null and trial_ends <= ? and expired = 0',
                      (now.isoformat(),))
    con.commit()
    return cur.rowcount


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/health':
            return self.reply(200, {'ok': True})
        if self.path == '/__ct/now' and app_clock.test_clock_enabled():
            return self.reply(200, {'now': app_clock.now().isoformat(timespec='seconds')})
        self.reply(404, {'error': 'not found'})

    def do_POST(self):
        if self.path != '/login':
            return self.reply(404, {'error': 'not found'})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            email, password = str(body['email']), str(body['password'])
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {'error': 'email and password are required'})
        con = connect()
        try:
            account = sign_in(con, email, password)
        finally:
            con.close()
        self.reply(200, account) if account else self.reply(401, {'error': 'wrong email or password'})

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
