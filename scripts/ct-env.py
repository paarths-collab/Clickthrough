#!/usr/bin/env python3
"""Run the local test environment declared in the `run:` block of flows.yaml.

  up        install if needed, boot as a managed process group, wait for each service
  seed      run run.seed, then run.reset_check if declared
  reset     run run.reset (fails if none is declared), then run.reset_check if declared
  down      stop what `up` started, and nothing else
  status    JSON: is it up and healthy
  personas  persona ids and how to become them (environment-variable NAMES only)
  accounts  init: generate test values for persona variables; check: each role signs in, and not with a wrong password
  snapshot  save, list, restore or delete a test data snapshot through run.snapshot
  clock     read, move or restore the server test clock through run.clock; job: run a run.jobs entry once
  prove     run the recipe from stopped and record which of its promises held

Only a local target with `confirmed_by` and `data: writable-test` is operated on: never one whose name reads as
production or staging, and no data step whose commands name a host off this machine or on a read_only target.
Children get a minimal environment plus the names listed in `run.env`.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlparse
import ipaddress
import yaml
from ct_core import atomic_json, redact, write_or_drop
import ct_env_accounts
import ct_env_clock
import ct_env_prove
import ct_env_snapshot

EXTENSIONS = (ct_env_accounts, ct_env_snapshot, ct_env_clock, ct_env_prove)

LOOPBACK = ('localhost', '127.0.0.1', '::1')
BASE_ENV = ('PATH', 'HOME', 'USER', 'LANG', 'LC_ALL', 'TMPDIR', 'TERM')
STEP_TIMEOUT = {'install': 600, 'seed': 120, 'reset': 120, 'reset_check': 120, 'stop': 30}
DATA_STEPS = ('seed', 'reset')
VAR = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
SAFE = re.compile(r'[A-Za-z0-9_-]+')
CREDENTIAL = re.compile(r'(?i)\b(?:pass(?:word|wd)?|pwd|secret|token|api[-_ ]?key)\b\s*(?:is|=|:)?\s*(\S+)')
FILLER = {'from', 'in', 'via', 'stored', 'env', 'set', 'seeded', 'see', 'the', 'as', 'a', 'an',
          'with', 'and', 'or', 'of', 'for', 'to', 'at', 'reset', 'file', 'variable', 'is', 'comes'}


class EnvError(ValueError):
    pass


def say(text):
    write_or_drop(sys.stdout, text + '\n')


# ---- registry and safety gate -------------------------------------------------

def read_registry(root):
    path = root / '.clickthrough/flows.yaml'
    try:
        data = yaml.safe_load(path.read_text())
    except OSError:
        raise EnvError('no .clickthrough/flows.yaml in ' + str(root))
    if not isinstance(data, dict):
        raise EnvError('flows.yaml must be a mapping')
    return data


def loopback_url(value, label):
    # A backslash or control character is read differently by browsers (\\ as /, tabs dropped) than here.
    if isinstance(value, str) and re.search(r'[\\\x00-\x1f\x7f]', value):
        raise EnvError(f'refusing: {label} contains a backslash or a control character, which browsers and this '
                       'check would read as different hosts')
    url = urlparse(value) if isinstance(value, str) else None
    if not url or url.scheme not in ('http', 'https') or not url.hostname:
        raise EnvError(f'{label} must be an http(s) URL on this machine')
    if url.hostname not in LOOPBACK:
        raise EnvError(f'refusing: {label} points at {url.hostname}, not this machine. ct-env only runs a local test stack')
    return url, url.port or (443 if url.scheme == 'https' else 80)


URL_START = re.compile(r'(?:[A-Za-z][A-Za-z0-9+.-]*:)+//')  # also jdbc:postgresql:// and similar stacked schemes
# A list of URLs in one value (ES_HOSTS=http://a:9200,http://b:9200, also ; or whitespace): split before each scheme://.
URL_LIST = re.compile(r'[\s,;]+(?=(?:[A-Za-z][A-Za-z0-9+.-]*:)+//)')
DSN_KEYS = r'(?:host|hostaddr|server|servername|data ?source|address|addr|network ?address)'  # libpq, ADO.NET, ODBC
DSN_HOST = re.compile(r'(?i)(?:^|[\s;(])' + DSN_KEYS + r'\s*=\s*([\'"]?)((?:\(local(?:db)?\))?[^;\'"\s()]*)\1')
LABEL = re.compile(r'[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?')
# A bare value such as db.example.com, db.example.com:5432, 10.0.0.5 or [2001:db8::1]:5432 (a *_HOST variable).
BARE_HOST = re.compile(r'(?i)(\[[0-9a-f:.%]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)+\.?)(?::\d+)?')
# [user[/password]@]host:port[/path]: db.example.com:5432/app, 10.0.0.5:6379/0, scott/tiger@db.example.com:1521/ORCL.
HOST_PORT = re.compile(r'(?i)(?:[^\s@]*@)?(\[[0-9a-f:.%]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?):(\d+)(?:[/?#:].*)?', re.S)
# user/password@host[/path] or user:password@host/path without a port: Oracle EZConnect scott/tiger@db.example.com/ORCL,
# u:p@db.example.com/app. A plain name@domain (an e-mail address) is not read: the userinfo needs a / or :, or a path.
USER_AT_HOST = re.compile(r'(?i)(?:[^\s@/:]+[/:][^\s@]*@(\[[0-9a-f:.%]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?)(?::\d+)?(?:[/?#].*)?'
                          r'|[^\s@/:]+@(\[[0-9a-f:.%]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?)(?::\d+)?[/?#].*)', re.S)
# Go MySQL user:pw@tcp(host:port)/db; Oracle jdbc:oracle:thin:@host:1521:SID, @//host:1521/svc and (HOST=host).
TCP_ADDRESS = re.compile(r'(?i)(?:^|[^a-z0-9_])(?:tcp|tcp4|tcp6|udp|udp4|udp6)\(([^)]*)\)')
ORACLE = re.compile(r'(?i)\bjdbc:oracle:[a-z0-9]+:[^@\s]*@(?:[a-z][a-z0-9+.-]*://|//)?(\[[^\]\s]*\]|[^:/?\s,;()\'"]*)|@//(\[[^\]\s]*\]|[^:/?\s,;()\'"]*)')
# Text that names a connection; when nothing in it parses as a host, the value is refused, not taken for local.
HOST_SHAPED = re.compile(r'(?i)://|(?:^|[^a-z0-9_])(?:tcp|tcp4|tcp6|udp|udp4|udp6)\(|\bjdbc:|@//|(?:^|[\s;(])' + DSN_KEYS + r'\s*=\s*[^\s;()]')
# Embedded and in-memory JDBC databases name no host: jdbc:h2:mem:x, jdbc:sqlite:app.db, jdbc:derby:memory:x.
EMBEDDED_JDBC = re.compile(r'(?i)jdbc:(?:sqlite|duckdb|h2:(?!tcp:|ssl:)|hsqldb:(?:mem|file|res):|derby:(?!//|net:))[^@]*')
# A web URL whose authority is missing or malformed (http:///host/x, http:/host/x, http:host): curl still connects to host.
WEB_ODD_URL = re.compile(r'(?i)(?:https?|wss?|ftps?|tftp|telnet|dict|gopher|ldaps?|mqtts?|rtsp|imaps?|pop3s?|smtps?):(?!//[^/])/*')
# A JSON object that names where to connect: {"host": "db.example.com"}, {"db_url": "postgres://..."}.
JSON_HOST = re.compile(r'(?i)"[a-z0-9_-]*(?:host|hostname|hostaddr|server|address|addr|url|uri|endpoint|dsn|'
                       r'connection_?string)"\s*:\s*"((?:[^"\\]|\\.)*)"')
LOCALE = re.compile(r'(?:[a-z]{2,3}(?:_[A-Z]{2})?|C|POSIX)\.[A-Za-z0-9-]+(?:@[A-Za-z]+)?')  # en_US.UTF-8, C.UTF-8
CANNOT_READ = '\x00unreadable'  # a value that names a connection this check cannot read; never local


def url_authorities(rest):
    """Authorities of the text after scheme://. Two readings are returned and both are checked:
    the standard one (userinfo ends at the last @ before the first / ? #), and one that lets an
    unencoded / in a password through (last @ before the first ? #), so neither hides a host. A backslash in the
    authority is read as / by browsers and Node (WHATWG) but as part of the name by curl and Python, so such an
    authority is refused (CANNOT_READ) instead of guessed at."""
    standard = re.split(r'[/?#]', rest, maxsplit=1)[0]
    lenient = re.split(r'[?#]', rest, maxsplit=1)[0]
    out = [CANNOT_READ] if '\\' in standard else []
    for text in (standard, lenient):
        text = re.split(r'[/;]', text[text.rfind('@') + 1:], maxsplit=1)[0]
        out.append(text)
    return out


def ipv6_literal(text):
    """The address when text is an IPv6 address without brackets (2001:db8::1, ::ffff:10.0.0.5, fe80::1%eth0)."""
    if text.count(':') < 2 or not re.search(r'\d', text):  # A::B is a Ruby or C++ name, not an address
        return None
    try:
        ipaddress.IPv6Address(text.split('%')[0])
    except ValueError:
        return None
    return text.lower()


def numeric_ipv4(host, loose=False):
    """True when host is an IPv4 address in a form the system resolver reads but that is not a plain dotted quad: an
    integer (167772165 is 10.0.0.5), hex or octal (0xa000005, 0x0a.0.0.5). A decimal integer counts only from 2**24,
    since a smaller number is a port, a count or a database index (3000:3000, --db 3). A short dotted form of decimals
    (10.1 is 10.0.0.1) reads as a version (1.2.3) and counts only when loose (the value of a destination option)."""
    if not re.fullmatch(r'(?i)(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}', host or ''):
        return False
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    parts = host.split('.')
    if all(p.isdigit() for p in parts):
        if len(parts) == 1:
            return int(host) >= 2 ** 24
        return len(parts) == 4 or loose
    return True


def address_path(part):
    """The address of an IP address written with no scheme, alone or before a path: 10.0.0.5/reset, 10.0.0.5:8080/x,
    [2001:db8::1], [2001:db8::1]:80/x, 2001:db8::1/reset, 0xa000005/x; None for other text."""
    head = re.split(r'[/?#]', part.strip(), maxsplit=1)[0]
    if head.startswith('['):
        inner, close, port = head[1:].partition(']')
        return inner.lower() if close and ipv6_literal(inner) and re.fullmatch(r'(?::\d*)?', port) else None
    if ipv6_literal(head):
        return head.lower()
    head = re.sub(r':\d+$', '', head)
    labels = head.split('.')
    if (len(labels) == 4 and all(x.isdigit() for x in labels)) or (numeric_ipv4(head) and not head.isdigit()):
        return head
    return None


def bare_host(part):
    """The host of one bare entry: a dotted name or address with an optional port, an IPv6 address with or without
    brackets, a hex address (0xa000005), or [user@]host:port[/path] (also with an integer address, 167772165:6379);
    None for other text. 1.2.3 is a version, not a host: a dotted name needs a letter in its last label or four
    numeric parts."""
    part = part.strip()
    if ipv6_literal(part):
        return part.lower()
    if numeric_ipv4(part) and not part.isdigit():
        return part
    if address_path(part):
        return '[' + address_path(part) + ']' if ':' in address_path(part) else address_path(part)
    match = USER_AT_HOST.fullmatch(part)
    if match and _dotted_host(match.group(1) or match.group(2)):
        return match.group(1) or match.group(2)
    head = re.split(r'[/?#]', part, maxsplit=1)[0]
    if head != part and _dotted_host(head):  # db.example.com/app: a scheme-less host and path
        return head
    match = BARE_HOST.fullmatch(part)
    if match and not LOCALE.fullmatch(part):
        host = match.group(1)
        labels = host.strip('[]').rstrip('.').split('.')
        if host.startswith('[') or re.search('[a-z]', labels[-1], re.I) or (len(labels) == 4 and all(x.isdigit() for x in labels)):
            return part
    match = HOST_PORT.fullmatch(part)
    if match and (not match.group(1).isdigit() or numeric_ipv4(match.group(1))) and not LOCALE.fullmatch(match.group(1)):
        return f'{match.group(1)}:{match.group(2)}'
    return None


def bare_hosts(value):
    """Hosts in a value that is only host[:port] entries (one, or a list separated by commas, semicolons or
    whitespace); [] for other text."""
    return [h for h in (bare_host(p) for p in re.split(r'[,;\s]+', value)) if h]


def value_hosts(value):
    """Hosts a value connects to: each URL in it (scheme://[user[:pw]@]host..., a comma-separated list of them), a
    key=value DSN (host=...), Go's tcp(host:port), Oracle's @host and @//host, or bare host[:port] entries; [] if it
    names none. A value that has the shape of a connection but yields no host gives CANNOT_READ."""
    value = value.strip()
    found, ports_allowed = [], []
    for match in JSON_HOST.finditer(value):
        inner = match.group(1).replace('\\"', '"')
        found += value_hosts(inner) or [inner]
    for element in URL_LIST.split(value):
        element = element.strip(' \t\r\n,')
        match = URL_START.match(element)
        odd = WEB_ODD_URL.match(element)
        if odd:  # http:///api.example.com/x: curl reads api.example.com; nothing at all is not local either
            found += [h or CANNOT_READ for h in url_authorities(element[odd.end():])]
        elif match:
            found += url_authorities(element[match.end():])
            try:
                found += [v for k, v in parse_qsl(urlsplit(element[match.end() - 2:]).query) if k.lower() in ('host', 'hostaddr')]
            except ValueError:  # a bracket that is not an IPv6 address: a curl range glob such as http://[a-c]pi.example.com
                found.append(CANNOT_READ)
        else:
            dsn = [m.group(2) for m in DSN_HOST.finditer(element)]
            ports_allowed += dsn  # Server=tcp:db,1433: the number after the comma is a port
            found += dsn or bare_hosts(element)
            # A URL later in the element, as the data-command scan reads one: jdbc:oracle:thin:@tcps://db.example.com,
            # jdbc:h2:mem:x;INIT=RUNSCRIPT FROM 'http://x.example.com/a.sql'.
            for inner in URL_START.finditer(element):
                found += url_authorities(element[inner.end():])
    found += [m.group(1) for m in TCP_ADDRESS.finditer(value)]
    found += [m.group(1) if m.group(1) is not None else m.group(2) for m in ORACLE.finditer(value)]
    hosts = []
    for item in found:
        for index, part in enumerate(unquote(item).split(',')):
            part = part.strip().lower()
            part = part[4:] if part.startswith('tcp:') else part
            if part.startswith('['):
                hosts.append(part[1:].partition(']')[0])
            elif part.startswith(('(local)', '(localdb)')):  # SQL Server's own machine
                hosts.append('localhost')
            elif ipv6_literal(part):
                hosts.append(part)
            elif not (part.isdigit() and index and item in ports_allowed):
                hosts.append(re.sub(r':[^:]*$' if part.count(':') == 1 else r':\d*$', '', part).rstrip('.'))
    embedded = EMBEDDED_JDBC.fullmatch(value) and not re.search(r'(?i)://|@|\b' + DSN_KEYS + r'\s*=', value)
    if not any(hosts) and HOST_SHAPED.search(value) and not embedded and not re.fullmatch(r'(?:[a-z][a-z0-9+.-]*:)+//(?:[^@/?#]*@)?(?:[/?#].*)?',
                                                                         value, re.I | re.S):
        return [CANNOT_READ]
    return hosts


# Words that mark a production or shared environment, matched in any case in a name's word parts (split at anything
# that is not a letter and at a lower-to-upper case change). The name is an extra refusal; the hosts decide what is local.
# - prod, production, preprod, preproduction, staging, prd, stg and uat also count run together with any other
#   letters before or after them (proddb, PRODUCTIONREPLICA, acmecorpprod, mycompanystaging, uatdb), unless the word
#   part is an ordinary English word (product, produce, prodigy, prodding, squat).
# - live and stage are English words that start and end many tool names (livekit, livebook, backstage, stagehand), so
#   they count only as a word part of their own (live, LIVE, liveDb, my-stage) or run together with one of
#   LIVE_STAGE_AFFIXES (livedb, stagedb, liveenv).
PRODUCTION_WORDS = frozenset({'prod', 'production', 'prd', 'preprod', 'preproduction', 'live', 'staging', 'stage', 'stg', 'uat'})
RUN_TOGETHER = ('preproduction', 'production', 'preprod', 'staging', 'prod', 'prd', 'stg', 'uat')  # longest first
NOT_PRODUCTION_START = ('produc', 'prodig', 'prodrom')
NOT_PRODUCTION = frozenset({'prodding', 'prodded', 'squat'})
LIVE_STAGE_AFFIXES = ('db', 'pg', 'sql', 'data', 'env', 'api', 'app', 'site', 'srv', 'server', 'cluster', 'eu', 'us')


def word_parts(text):
    """Lower-case word parts of a name: split at anything that is not a letter, and at camelCase humps."""
    text = str(text)
    camel = re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+', text)
    return {w.lower() for w in camel} | set(re.findall(r'[a-z]+', text.lower()))


def production_word(text, words=PRODUCTION_WORDS):
    """The first production-like word in text by the rules above, or None. The run-together rules read the
    lower-cased parts, so PRODUCTIONREPLICA, productionreplica and ProductionReplica all count."""
    parts = sorted(word_parts(text))
    for part in parts:
        if part in words:
            return part
    for part in parts:
        for word in RUN_TOGETHER:
            if word not in words or not (part.startswith(word) or part.endswith(word)):
                continue
            if len(word) <= 4 and (part in NOT_PRODUCTION or part.startswith(NOT_PRODUCTION_START)):
                continue  # product, producer, prodigy (production and preprod are long words, read before this)
            return word
        for word in ('live', 'stage'):
            if word in words and any(part in (word + a, a + word) for a in LIVE_STAGE_AFFIXES):
                return word
    return None


def local_host(host):
    """Loopback, a Unix socket path, a single-label name (a compose service such as db), host.docker.internal,
    or a name under .localhost or .test. A single-label name with a production-like word part (prod-db, live)
    is not taken for a local container."""
    if not host or host.startswith('/') or host == 'localhost' or host == 'host.docker.internal':
        return True
    if host.endswith(('.localhost', '.test')):
        return True
    try:
        ip = ipaddress.ip_address(host.split('%')[0])
    except ValueError:
        try:  # shorthand IPv4 forms such as 127.1 or 0x7f000001
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except (OSError, ValueError):
            return bool(LABEL.fullmatch(host)) and production_word(host) is None
    if getattr(ip, 'ipv4_mapped', None):  # ::ffff:10.0.0.5 is 10.0.0.5
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def loopback_host(host):
    """Loopback only: localhost, a name under .localhost, or a loopback address. ssh and its family connect to
    no compose service, and ssh's own config can give any other name a remote HostName."""
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host.split('%')[0]).is_loopback
    except ValueError:
        return False


# ---- where a data command connects ------------------------------------------------
#
# A string command runs through bash, so it is read the way bash reads it: quotes are removed, $NAME and ${NAME}
# expand to the value the step's environment gives them when ct-env knows it, and anything else ($0, $1, a name the
# command may set, $(...), `...`, $((...))) is unresolved and refused; $(...), `...` and <(...) are also read as
# commands of their own, and a here-document is read as commands only when a shell reads it. An argument array is
# read word for word. Each simple command (split at ; & | ( ) and newlines) is then read for the hosts it names.
# Hosts it reaches through a script in another language or a file it reads are not seen.

UNREADABLE = '\x00'  # stands for text only the shell knows: a command substitution
UNRESOLVED = UNREADABLE + 'unresolved '  # an expansion whose value this check cannot know: never local
SPLIT = '\x01'  # where bash splits the unquoted value of a known variable into words
# Shell parameters whose value cannot name a host (numbers, flags, bash's version and counters), with a value of the
# same kind. $0..$9, $@ and $* are not among them: they are never resolved ($0 is the first argument after the
# script in bash -c SCRIPT ARG). Nor are $PWD and $OLDPWD, which cd changes without naming them. A named one the
# command may set (printf -v SHLVL ...) is not resolved either.
SHELL_KNOWN = {'?': '0', '#': '0', '$': '0', '!': '0', '-': 'hB', 'BASH_VERSION': '5.2.0(1)-release',
               'BASHPID': '0', 'PPID': '0', 'UID': '0', 'EUID': '0', 'RANDOM': '0', 'SECONDS': '0', 'LINENO': '0',
               'SHLVL': '1'}
# Variables ct-env itself gives a data command, by the command's label, with a value of the same kind (a local
# folder, a time). Every other CT_ name except CT_BASE_URL is unset in a data step, so it is not resolved there.
STEP_KNOWN = {'run.snapshot.restore': {'CT_SNAPSHOT_DIR': '/project/.clickthrough/snapshots/x/data'},
              'run.clock.set': {'CT_CLOCK_TO': '2030-01-01T00:00:00Z'}}
# Names a client may read a destination from in its environment: a variable the command sets other than by a
# NAME=value word (read PGHOST, printf -v DATABASE_URL ..., for REDIS_URL in ...) is refused when it is one of
# these or a run.env name.
DESTINATION_NAME = re.compile(r'(?i)(?:[A-Za-z_][A-Za-z0-9_]*)?(?:host|hostname|hostaddr|server|servers|hosts|_addr|addr'
                              r'|address|url|uri|dsn|endpoint|service|servicefile|brokers?|connection|conn|conninfo'
                              r'|connection_string|sysconfdir)|PGSERVICE|PGSERVICEFILE|PGSYSCONFDIR|PGDATABASE')
# Builtins that set a variable named by an operand (read NAME, printf -v NAME, for NAME in ...).
SETTERS = frozenset('read printf mapfile readarray getopts declare typeset local export readonly unset for select '
                    'wait coproc let'.split())
# Words after which a word starts a command: `if . ./vars.sh; then`, `builtin source vars.sh`.
COMMAND_PREFIX = frozenset('if then do else elif while until { ! time builtin command exec'.split())
SOURCED = UNREADABLE + 'sourced'  # the command runs a file in its own shell (source FILE, . FILE)
SETS = UNREADABLE + 'sets '  # the command sets this variable other than by a NAME=value word
# How $NAME is read during one scan: known maps a name to its value in the step's environment (None: unset there);
# unresolved collects the expansions whose value is not known, or is None when they are read as empty instead
# (the second reading of an argument array, which no shell expands); commands collects the simple commands read as
# shell code; removed holds the names the command may set itself, which are not known even when known lists them.
# ifs is set when the command may change IFS (IFS=Q, declare IFS=Q, read IFS): bash then splits the unquoted
# value of a known variable at characters this check does not know, so that expansion is unresolved too.
_EXPANSION = {'known': {}, 'unresolved': None, 'commands': None, 'removed': frozenset(), 'ifs': False}
# A shell reads its script from stdin that a program other than echo, printf or cat writes (gen | bash): never local.
# The operands of echo and printf piped into a shell are read as the script; cat prints its files (like bash FILE,
# which runs a file as a command of its own) or its here-document or here-string, which is read.
STDIN_SCRIPT = UNREADABLE + 'stdin-script'
SHELLS = frozenset({'sh', 'bash', 'zsh', 'dash', 'ksh', 'mksh', 'ash', 'fish', 'su', 'runuser', 'flock',
                    'csh', 'tcsh', 'rbash', 'yash', 'posh', 'pwsh', 'powershell'})
# Text fed to a shell or interpreter at run time is refused in every form, whatever the text says: the check reads
# the command, not what a program writes or what a here-document holds once bash has expanded it. Each entry is
# FEEDS + the construct, which the refusal names. This is a fail-closed rule for mistakes, not a security boundary.
FEEDS = UNREADABLE + 'feeds '
FEED_HEREDOC = FEEDS + 'a here-document (<<EOF)'
FEED_HERESTRING = FEEDS + "a here-string (<<< '...')"
FEED_PROCESS = FEEDS + 'a process substitution (<(...) or >(...))'
FEED_PIPE = FEEDS + 'a pipe into a shell or interpreter (... | bash, ... | python3, ... | ssh, ... | xargs)'
FEED_ECHO = FEEDS + 'echo or printf piped into another command'
FEED_EVAL = FEEDS + 'eval'
FEED_SUDO_SHELL = FEEDS + 'sudo -s or sudo -i (a shell)'
FEED_SSH_COMMAND = FEEDS + 'ssh with a remote command'
FEED_SSH_STDIN = FEEDS + 'ssh reading stdin (< FILE)'
# A backslash in a libpq host value (host='db\\.example.com', -h 'db\\.example.com'): libpq removes it in a
# connection string, so the host it connects to is not the text this check reads.
BACKSLASH_HOST = UNREADABLE + 'backslash-host'
LIBPQ_HOST = re.compile(r'(?i)(?:^|[\s;\'"(,=])(?:host|hostaddr)\s*=\s*(?:\'((?:[^\'\\]|\\.)*)\'?|"([^"]*)"?|([^\s;\'"]*))')
# Programs that run the text they read on stdin as code: shells, interpreters, and programs that turn their stdin
# into commands or arguments (ssh to a remote shell, xargs, parallel).
INTERPRETER = re.compile(r'(?:python|pypy|perl|ruby|php|lua|luajit|tclsh|wish|node|nodejs|deno|bun|Rscript|R|irb|'
                         r'jshell|osascript|ts-node|tsx|julia|groovy|guile|racket|elixir|erl|ghci|ksh93|busybox|'
                         r'ssh|xargs|parallel)[0-9.]*(?:\.exe)?')
# Programs that run the command given as their operands: an echo or printf they run counts as piped.
WRAPPERS = frozenset({'command', 'builtin', 'exec', 'nohup', 'time', 'env', 'sudo', 'doas', 'nice', 'ionice',
                      'timeout', 'stdbuf', 'chrt', 'taskset', 'setsid', 'unbuffer', 'runuser', 'su', 'chroot'})


def _shell_word(word):
    """Whether a word names a shell: bash, /bin/sh, also with .exe (bash.exe, powershell.exe, cmd.exe) or a
    version suffix (bash5.2, pwsh7)."""
    name = os.path.basename(word).lower()
    exe = name.endswith('.exe')
    name = name[:-4] if exe else name
    return name in SHELLS or re.sub(r'[0-9][0-9.]*$', '', name) in SHELLS or (exe and name == 'cmd')


# Client programs whose own short option names the server: mysql -h db, mysql -hdb, sqlcmd -S db.
SHORT_HOST_OPTION = {
    **dict.fromkeys(('mysql', 'mysqldump', 'mysqladmin', 'mysqlimport', 'mysqlshow', 'mysqlcheck', 'mysqlpump', 'mysqlsh',
                     'mariadb', 'mariadb-dump', 'mariadb-admin', 'mariadb-import', 'mariadb-check',
                     'psql', 'pg_dump', 'pg_dumpall', 'pg_restore', 'pg_isready', 'pgbench', 'createdb', 'dropdb',
                     'createuser', 'dropuser', 'vacuumdb', 'reindexdb', 'clusterdb', 'redis-cli', 'valkey-cli',
                     'keydb-cli', 'mongodump', 'mongorestore', 'mongoimport', 'mongoexport', 'mongostat', 'mongotop',
                     'clickhouse-client', 'clickhouse', 'memtier_benchmark'), '-h'),
    **dict.fromkeys(('sqlcmd', 'bcp', 'osql'), '-S'),
}
# Network clients whose operands are addresses, with or without a scheme (curl api.example.com/reset,
# nc db.example.com 6379), and for each: options whose next word is not an address, options whose value is one,
# and whether every operand is an address or only the first.
NETWORK_TOOLS = {
    'curl': ('-o --output -d --data --data-raw --data-binary --data-urlencode --data-ascii --json -H --header -X --request '
             '-u --user -A --user-agent -e --referer -b --cookie -c --cookie-jar -F --form --form-string -T --upload-file '
             '-w --write-out -m --max-time --connect-timeout -K --config -E --cert --key --cacert --capath -r --range '
             '-C --continue-at -Y --speed-limit -y --speed-time -z --time-cond --retry --retry-delay --retry-max-time '
             '--limit-rate --max-filesize --output-dir -D --dump-header --trace --trace-ascii --stderr --oauth2-bearer '
             '--cert-type --key-type --pass --interface --local-port --max-redirs --expect100-timeout --keepalive-time '
             '-Q --quote --mail-from --mail-rcpt --ciphers --tls-max --variable --url-query --etag-save --etag-compare '
             '--hsts --alt-svc --create-file-mode -t --telnet-option --unix-socket --abstract-unix-socket -U --proxy-user',
             '-x --proxy --preproxy --url --doh-url --socks4 --socks4a --socks5 --socks5-hostname --resolve --connect-to',
             'all'),
    'wget': ('-O --output-document -o --output-file -a --append-output -P --directory-prefix --header --post-data '
             '--post-file --method --body-data --body-file -U --user-agent --user --password --http-user --http-password '
             '-t --tries -T --timeout -w --wait -e --execute -i --input-file --load-cookies --save-cookies -l --level '
             '-A --accept -R --reject -D --domains --exclude-domains -I -X --ca-certificate --certificate --private-key '
             '--bind-address -Q --quota --limit-rate --referer --restrict-file-names --progress',
             '-B --base', 'all'),
    'aria2c': ('-d --dir -o --out -i --input-file -x -s -j --header --user-agent', '--all-proxy --http-proxy --https-proxy', 'all'),
    'http': ('-a --auth -A --auth-type -o --output --session --session-read-only --verify --cert --cert-key --print -p '
             '--style -s --format-options --max-redirects --timeout --pretty --boundary --response-charset '
             '--response-mime --default-scheme --ssl --ciphers --cert-key-pass -P --history-print', '--proxy', 'httpie'),
    'nc': ('-p -s -w -i -q -e -c -X -I -O -T -V -m --source-port --source --wait --exec --sh-exec --proxy-type --proxy-auth',
           '-x --proxy', 'first'),
    'telnet': ('-l -n -e -b', '', 'first'),
    'mongosh': ('-u --username -p --password --authenticationDatabase --authenticationMechanism -f --file --eval --port '
                '--tlsCertificateKeyFile --tlsCAFile', '', 'first'),
    'cqlsh': ('-u -p -k -f -e --username --password --keyspace --file --execute --cqlshrc --connect-timeout '
              '--request-timeout --encoding --cqlversion --protocol-version', '', 'first'),
    'grpcurl': ('-d -H -rpc-header -reflect-header -proto -import-path -protoset -cert -key -cacert -authority '
                '-servername -max-time -connect-timeout -format -user-agent', '', 'first'),
    'websocat': ('-H --header --protocol', '', 'all'),
    'ftp': ('-P -o', '', 'first'),
}
for _alias, _tool in (('wget2', 'wget'), ('https', 'http'), ('xh', 'http'), ('xhs', 'http'), ('httpie', 'http'),
                      ('curlie', 'curl'), ('ncat', 'nc'), ('netcat', 'nc'), ('mongo', 'mongosh'), ('lftp', 'ftp'),
                      ('tftp', 'ftp')):
    NETWORK_TOOLS[_alias] = NETWORK_TOOLS[_tool]
# Options and assignments whose value is often a destination: --db db.example.com, --url=..., --brokers a,b.
HINT_OPTION = re.compile(r'(?i)--?[a-z0-9_-]*(?:db|database|url|uri|target|endpoint|addr|address|dsn|broker|brokers|'
                         r'redis|mongo|remote|hosts|servers|ip|cluster|nodes|seeds|bootstrap-servers?|connection|conn)')
# Assignments and options that pick an environment by name: RAILS_ENV=production, --env=production, --context prod-x.
SETTING_NAME = re.compile(r'(?i)(?:[A-Za-z0-9_]*_)?(?:env|environment|stage|profile|context|settings|settings_module|'
                          r'mode|tier|namespace)')
SETTING_OPTION = re.compile(r'(?i)--?(?:env|environment|stage|profile|context|kube-context|settings|configuration|'
                            r'mode|tier|namespace)')
PRODUCTION_SETTING = UNREADABLE + 'production-setting'
# Assignments whose value is a module, path or locale: only literal hosts (an address, host:port) are read in them.
NOT_HOST_NAME = re.compile(r'(?i)LANG|LANGUAGE|LC_[A-Z]+|TZ|[A-Za-z0-9_]*(?:_MODULE|_FILE|_PATH|_DIR|PATH)')
HTTP_METHODS = frozenset('GET HEAD POST PUT PATCH DELETE OPTIONS TRACE CONNECT'.split())
# Options of network clients whose value is a request body or header: data, not where the client connects
# (curl -d '{"url":"https://example.com"}' localhost:3000/api/links).
DATA_OPTIONS = frozenset(('-d --data --data-raw --data-binary --data-urlencode --data-ascii --json -F --form --form-string '
                          '-H --header --post-data --body-data --raw').split())
REMOTE_SHELLS = frozenset({'ssh', 'scp', 'sftp', 'rsync', 'mosh'})
SSH_VALUE_OPTIONS = frozenset('bcDEeFiJLlmOoPpQRSWwBI')  # ssh, scp, sftp: the options that take a value
HOST_FLAG = re.compile(r'(?i)--?[a-z0-9_-]*(?:host|hostname|hostaddr|server)')  # long forms; -H is often a header
HOST_NAME = re.compile(r'(?i)[A-Za-z_][A-Za-z0-9_]*(?:host|hostname|hostaddr|server|_addr)')
SIMPLE_HOST = re.compile(r'(?i)\[[0-9a-f:.%]+\](?::\d+)?|[a-z0-9_.-]+(?::\d+)?')
# A value may be quoted, as libpq and ADO.NET allow: host='db.example.com', Server="db.example.com".
DSN_IN_TEXT = re.compile(r'(?i)(?:^|[\s;\'"(,=])' + DSN_KEYS +
                         r'\s*=\s*(?:\'((?:[^\'\\]|\\.)*)\'|"([^"]*)"|([^;\'"\s]*))')
# A URL whose scheme is missing (://api.example.com/x, :/api.example.com/x): what a scheme from an empty variable
# leaves. curl still connects to the host after it.
NO_SCHEME = re.compile(r'(?:-{0,2}[A-Za-z_][A-Za-z0-9_-]*\+?=)?:/+')
SOCAT_ADDRESS = re.compile(r'(?i)(tcp[46]?|tcp[46]?-connect|openssl|openssl-connect|ssl|udp[46]?|udp[46]?-connect|'
                           r'udp[46]?-sendto|sctp[46]?|sctp[46]?-connect|proxy|proxy-connect|socks4a?|socks5|'
                           r'exec|system):(.*)', re.S)
# A value after -h is a host for a program not listed above only when it looks like one: an address, or a dotted
# name that does not end in a file extension (du -h data.json, sort -h sizes.txt read no host).
FILE_EXTENSIONS = frozenset(('txt json csv tsv sql log yaml yml xml gz tgz zip tar bz2 xz zst dump db sqlite sqlite3 sh py '
                             'js mjs cjs ts rb pl php md html htm css conf cfg ini env toml lock out err bak tmp dat bin '
                             'parquet pdf png jpg jpeg gif svg cql').split())
# Extensions that are also top-level domains: in an inline assignment, db.acme.pl (three parts or more) is a host,
# as it is in run.env, and seed.py (two parts) is a file.
TLD_EXTENSIONS = frozenset('pl sh py md zip'.split())


def _closing(text, i, opener, closer):
    """Index of the closer that matches the opener just before i, skipping quoted text; len(text) if none."""
    depth, n = 1, len(text)
    while i < n:
        c = text[i]
        if c == '\\':
            i += 2
            continue
        if c == "'":
            j = text.find("'", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == '"':
            i = _double_quoted(text, i + 1, [])[0]
            continue
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _ansi_c(text):
    try:
        return text.encode('latin-1', 'backslashreplace').decode('unicode_escape')
    except (UnicodeDecodeError, UnicodeEncodeError):
        return UNREADABLE


def _unresolved(token):
    """What an expansion whose value is not known stands for: recorded and never local, or empty when read as such."""
    if _EXPANSION['unresolved'] is None:
        return ''
    _EXPANSION['unresolved'].append(token)
    return UNREADABLE


def _parameter(name):
    """(known, value) of a shell parameter in the step's environment; value None when it is unset there."""
    if name in _EXPANSION['removed']:
        return False, None
    if name in SHELL_KNOWN:
        return True, SHELL_KNOWN[name]
    known = _EXPANSION['known']
    return (True, known[name]) if name in known else (False, None)


def _dollar(text, i, nested):
    """(index after the expansion at text[i] == '$', what it stands for here). A variable is replaced by its value
    when the step's environment fixes it (a run.env name, ct-env's own CT_ names, the base names, bash's counters);
    any other variable, a positional parameter, $(...) and $((...)) are unresolved (see _unresolved)."""
    n = len(text)
    nxt = text[i + 1:i + 2]
    if nxt == "'":  # $'...' with C escapes
        j = i + 2
        while j < n and text[j] != "'":
            j += 2 if text[j] == '\\' else 1
        return j + 1, _ansi_c(text[i + 2:j])
    if nxt == '"':
        return _double_quoted(text, i + 2, nested)
    if text.startswith('$((', i):
        return min(_closing(text, i + 3, '(', ')') + 2, n), _unresolved('$((...))')
    if nxt == '(':
        j = _closing(text, i + 2, '(', ')')
        nested.append(text[i + 2:j])
        return j + 1, _unresolved('$(...)')
    if nxt == '{':
        j = _closing(text, i + 2, '{', '}')
        body = text[i + 2:j]
        match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-])(?:(:?)([-+])(.*))?', body, re.S)
        if not match:  # ${#NAME}, ${!NAME}, ${NAME/x/y}, ${NAME:=x}, ${NAME[0]}: not worked out here
            name = re.match(r'[#!]?([A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-])?', body).group(1)
            return j + 1, _unresolved('$' + name if name else '${...}')
        name, colon, kind, word = match.groups()
        known, value = _parameter(name)
        if not known:
            return j + 1, _unresolved('$' + name)
        if kind is None:
            return j + 1, value or ''
        empty = value is None or (colon == ':' and value == '')
        if (kind == '-') == empty:  # ${NAME:-default} when empty, ${NAME:+alternate} when set
            return j + 1, ' '.join(w for cmd in _shell_read(word, nested, [])[0] for w in cmd)
        return j + 1, value if kind == '-' else ''
    match = re.match(r'[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]', text[i + 1:])
    if match:
        known, value = _parameter(match.group())
        return i + 1 + match.end(), (value or '') if known else _unresolved('$' + match.group())
    return i + 1, '$'


def _double_quoted(text, i, nested):
    """(index after the closing quote, the text inside "..." starting at i, expanded)."""
    out, n = [], len(text)
    while i < n and text[i] != '"':
        c = text[i]
        if c == '\\' and i + 1 < n:
            nxt = text[i + 1]
            if nxt != '\n':
                out.append(nxt if nxt in '$`"\\' else c + nxt)
            i += 2
        elif c == '$':
            i, part = _dollar(text, i, nested)
            out.append(part)
        elif c == '`':
            j = text.find('`', i + 1)
            j = n if j < 0 else j
            nested.append(text[i + 1:j])
            out.append(_unresolved('`...`'))
            i = j + 1
        else:
            out.append(c)
            i += 1
    return i + 1, ''.join(out)


def _shell_read(text, nested, data):
    """Simple commands of a bash script as lists of words. Scripts inside $(...), `...`, <(...) and here-documents
    read by a shell go to nested; other here-document bodies go to data."""
    commands, words, word, in_word, literal = [], [], [], False, False
    heredocs, drop_next, i, n = [], False, 0, len(text)
    piped = set()  # indexes of commands whose output a | sends to the next command
    herestrings, herestring_next = [], False  # (index of the command, the here-string word): bash <<< 'SCRIPT'
    stdin_from = set()  # indexes of commands whose stdin a < FILE (or <&N) redirection sets
    # ( ... ) | cmd: the commands of a subshell whose output is piped, as (first, last) indexes; parens holds the
    # index of the first command of each open subshell, closed the subshell that just ended (none once a command follows)
    piped_groups, parens, closed = [], [], None

    def end_word():
        nonlocal word, in_word, drop_next, literal, herestring_next
        if in_word:
            text_word = ''.join(word)
            if herestring_next:
                herestrings.append((len(commands), text_word.replace(SPLIT, ' ')))
                herestring_next = False
            # An unquoted expansion is split into words at whitespace, and one that leaves nothing, unquoted,
            # is no word at all: mysql -h $EMPTY db.example.com is mysql -h db.example.com.
            pieces = [p for p in text_word.split(SPLIT) if p] if SPLIT in text_word else [text_word]
            if text_word == '' and not literal:
                pieces = []
            for k, piece in enumerate(pieces):
                if k or not drop_next or piece.startswith(('/dev/tcp/', '/dev/udp/')):
                    words.append(piece)  # bash's > /dev/tcp/host/port connects: kept to be read
            drop_next = False
        word, in_word, literal = [], False, False

    def shell_reads(index):
        """A here-document of commands[index] is a script when a shell is any word of that command (bash <<EOF,
        sudo -u app bash <<EOF, timeout 60 bash <<EOF) or of a command its output is piped into (cat <<EOF | bash)."""
        while index < len(commands):
            if any(_shell_word(w) for w in commands[index]):
                return True
            if index not in piped:
                return False
            index += 1
        return False

    def end_command():
        nonlocal closed
        end_word()
        if words:
            commands.append(words[:])
            words.clear()
            closed = None

    while i < n:
        c = text[i]
        if c == '\\':
            if text[i + 1:i + 2] != '\n':
                word.append(text[i + 1:i + 2])
                in_word = literal = True
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            word.append(text[i + 1:j])
            in_word, literal, i = True, True, j + 1
        elif c == '"':
            i, part = _double_quoted(text, i + 1, nested)
            word.append(part)
            in_word = literal = True
        elif c == '$':
            quoted = text[i + 1:i + 2] in ('"', "'")
            start = i
            i, part = _dollar(text, i, nested)
            if _EXPANSION['ifs'] and not quoted and part not in ('', '$') and UNREADABLE not in part:
                # IFS=Q; psql $X: bash splits X at Q, so its words are not known
                part = _unresolved(re.sub(r'[{}]', '', text[start:i]).split(':')[0] + ' (the command changes IFS)')
            word.append(part if quoted or part == '$' else re.sub(r'[ \t\n]+', SPLIT, part))
            in_word = True
            literal = literal or quoted or part == '$'
        elif c == '`':
            j = text.find('`', i + 1)
            j = n if j < 0 else j
            nested.append(text[i + 1:j])
            word.append(_unresolved('`...`'))
            in_word, i = True, j + 1
        elif c == '#' and not in_word:
            j = text.find('\n', i)
            i = n if j < 0 else j
        elif c in ' \t':
            end_word()
            i += 1
        elif c == '\n':
            end_command()
            i += 1
            for delimiter, strip, index in heredocs:
                to_shell = shell_reads(index)
                lines = []
                while i < n:
                    j = text.find('\n', i)
                    j = n if j < 0 else j
                    line = text[i:j]
                    i = j + 1
                    if (line.lstrip('\t') if strip else line) == delimiter:
                        break
                    lines.append(line)
                (nested if to_shell else data).append('\n'.join(lines))
            heredocs = []
        elif c in '<>' and text[i + 1:i + 2] == '(':  # process substitution
            j = _closing(text, i + 2, '(', ')')
            nested.append(text[i + 2:j])
            nested.append(FEED_PROCESS)
            word.append(UNREADABLE)
            in_word, i = True, j + 1
        elif c in '<>':
            descriptor = ''
            if in_word and ''.join(word).isdigit():  # 2>file: the digits name a descriptor
                descriptor, word, in_word = ''.join(word), [], False
            end_word()
            if text.startswith('<<<', i):
                i += 3  # a here-string is a word of the command, and the script when a shell reads it
                herestring_next = True
                nested.append(FEED_HERESTRING)
            elif text.startswith('<<', i):
                nested.append(FEED_HEREDOC)
                strip = text.startswith('<<-', i)
                i += 3 if strip else 2
                while i < n and text[i] in ' \t':
                    i += 1
                j = i
                while j < n and text[j] not in ' \t\n;&|()<>':
                    j += 1
                delimiter = re.sub(r'[\'"\\]', '', text[i:j])
                heredocs.append((delimiter, strip, len(commands)))  # read once the line ends
                i = j
            else:
                if c == '<' and descriptor in ('', '0'):
                    stdin_from.add(len(commands))
                i += 1
                while i < n and text[i] in '<>&|':
                    i += 1
                drop_next = True  # the redirection's file is not an operand
        elif c in ';&|()':
            pipe = c == '|' and text[i + 1:i + 2] not in ('|',) and text[i - 1:i] != '|'
            end_command()
            if pipe and commands:
                piped.add(len(commands) - 1)
                if closed is not None:
                    piped_groups.append(closed)
            if c != ')':
                closed = None
            if c == '(':
                parens.append(len(commands))
            elif c == ')' and parens:
                first = parens.pop()
                closed = (first, len(commands) - 1) if first < len(commands) else None
            i += 1
        else:
            word.append(c)
            in_word = literal = True
            i += 1
    end_command()
    for index, body in herestrings:  # bash <<< 'SCRIPT', cat <<< 'SCRIPT' | sh: read like a here-document
        if shell_reads(index):
            nested.append(body)
    def program_of(words):
        start = next((k for k, w in enumerate(words) if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\+?=.*', w, re.S)),
                     len(words))
        return (os.path.basename(words[start]), words[start + 1:]) if start < len(words) else ('', [])

    def runs_stdin(words):
        return any(_shell_word(w) or INTERPRETER.fullmatch(os.path.basename(w)) for w in words)

    def echoes(group):
        return any(os.path.basename(w) in ('echo', 'printf') for words in group for w in words)

    # Compound commands whose output a | can send on: { ...; }, if ... fi, for/while/until/select ... done,
    # case ... esac, each as (first, last) command indexes, the last being the closing word's command.
    compound, opened = {}, []
    for k, cmd in enumerate(commands):
        for w in cmd:
            if w in ('{', 'if', 'for', 'while', 'until', 'select', 'case'):
                opened.append(k)
            elif w in ('}', 'fi', 'done', 'esac'):
                if opened:
                    compound[k] = opened.pop()
            elif w not in ('!', 'then', 'do', 'else', 'elif', 'time'):
                break
    functions = set(re.findall(r'(?:^|[\s;&|({])(?:function\s+)?([A-Za-z_][A-Za-z0-9_.:-]*)\s*\(\s*\)', text)
                    + re.findall(r'(?:^|[\s;&|({])function\s+([A-Za-z_][A-Za-z0-9_.:-]*)', text))
    for first, last in piped_groups:  # ( echo a; ./gen ) | psql
        if echoes(commands[first:last + 1]):
            nested.append(FEED_ECHO)
    for index in sorted(piped):  # any text piped into a shell or interpreter; echo or printf piped anywhere
        if index + 1 < len(commands) and runs_stdin(commands[index + 1]):
            nested.append(FEED_PIPE)
        program, operands = program_of([w for w in commands[index] if w not in ('!', 'then', 'do', 'else', '{')])
        if program in WRAPPERS and echoes([operands]):
            program = 'echo'  # sudo -u app echo, timeout 5 printf, nice -n 5 echo: a wrapper running echo or printf
        if index in compound and echoes(commands[compound[index]:index + 1]):
            program = 'echo'  # { echo a; echo b; } | psql, if ...; then printf ...; fi | psql, for ... done | psql
        if program in functions and echoes(commands):
            program = 'echo'  # f() { printf ...; }; f | psql: a function, in a script that runs echo or printf
        if program in ('echo', 'printf'):
            nested.append(FEED_ECHO)
    for index in sorted(stdin_from):  # ssh localhost < script.sh: the remote shell runs the file
        if index < len(commands) and any(os.path.basename(w) == 'ssh' for w in commands[index]):
            nested.append(FEED_SSH_STDIN)
    for index in sorted(piped):  # echo 'SCRIPT' | bash, printf '%s' 'SCRIPT' | sh, gen | bash
        if index + 1 >= len(commands) or not any(_shell_word(w) for w in commands[index + 1]):
            continue
        while True:  # back through cat and tee, which pass the text on: cat <<EOF | tee x.log | bash
            program, operands = program_of(commands[index])
            if program in ('echo', 'printf'):
                nested.extend(w for w in operands if not re.fullmatch(r'-[A-Za-z]+', w))
            elif program not in ('cat', 'tee'):
                nested.append(STDIN_SCRIPT)
            if program not in ('cat', 'tee') or index - 1 not in piped:
                break
            index -= 1
    return commands, nested, data


def _sqlserver(value):
    """The host in a SQL Server address: tcp:db.example.com,1433, db\\INSTANCE, np:\\\\db\\pipe\\..., (local), ."""
    value = re.sub(r'(?i)^(?:tcp|np|lpc|admin):', '', value.strip())
    if value.lower().startswith(('(local)', '(localdb)')) or value == '.' or value.startswith('.\\'):
        return 'localhost'
    return re.split(r'[\\,]', value.lstrip('\\'))[0]


def option_hosts(value):
    """Hosts in the value of a host option or a *_HOST assignment: a URL or DSN, a SQL Server address, a replica set
    (rs0/h1:27017,h2:27017), or bare host[:port] entries, single-label names and IPv6 without brackets included. A
    value that is none of these (a brace list, a glob, a command substitution, any other text) is returned whole, so
    it is never taken for a local host."""
    value = value.strip()
    hosts = value_hosts(value)
    if hosts:
        return hosts
    if re.match(r'(?i)(?:tcp|np|lpc|admin):|\\\\|\(local', value) or re.search(r',\d+$|\\', value):
        value = _sqlserver(value)
    replica = re.fullmatch(r'[A-Za-z0-9_-]+/([^/]+)', value)
    entries = (replica.group(1) if replica else value).split(',')
    out = []
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        if ipv6_literal(entry):
            out.append(entry.lower())
        elif SIMPLE_HOST.fullmatch(entry):
            host = entry.lower()
            out.append(host[1:].partition(']')[0] if host.startswith('[') else re.sub(r':\d*$', '', host).rstrip('.'))
        else:
            out.append(entry)
    return out


def _host_like(value, destination=False):
    """For a program not known to take a host: an address, or a dotted name that does not end in a file extension.
    destination: the value of an option whose name says it is a destination, where an integer, hex or short dotted
    address (--db 167772165, --target=10.1) counts too."""
    host = option_hosts(value)
    if not host or not host[0] or re.search(r'\s', host[0]):
        return False
    if re.search(r'[{}*?`' + UNREADABLE + ']', host[0]):
        return True
    if numeric_ipv4(host[0], loose=destination):
        return True
    labels = host[0].strip('[]').split('.')
    if ':' in host[0].strip('[]') or (len(labels) == 4 and all(x.isdigit() for x in labels)):
        return True
    return len(labels) > 1 and labels[-1].isalpha() and labels[-1].lower() not in FILE_EXTENSIONS


def _address(word, port_only=False, httpie=False):
    """The host of an operand of a network client: scheme://host/... (also with a malformed authority such as
    http:///host/x, or no scheme at all, ://host/x), [user[:password]@]host[:port][/path] (an empty user too:
    @host/x), or none. port_only: a bare number is a port here (nc -l 8080, nc host 6379), not an integer address.
    httpie: :3000/path is httpie's shorthand for localhost."""
    if URL_START.match(word) or WEB_ODD_URL.match(word):
        return value_hosts(word)
    if re.match(r'(?i)file:', word):
        return []  # a local file
    if word == '-':
        return []  # stdin
    spec = re.split(r'[/?#]', word, maxsplit=1)[0].rpartition('@')[2]
    if httpie and re.fullmatch(r':\d*', spec) and not re.match(r':/', word):
        return ['localhost']  # httpie's :3000/path
    if re.match(r':/', word):
        return value_hosts('http://' + word.lstrip(':/')) or [CANNOT_READ]
    if spec.startswith(':'):
        return [CANNOT_READ]  # :3000/x for any other client: no host this check can read
    if not spec or (spec.isdigit() and port_only and not numeric_ipv4(spec)):
        return []  # a port
    if ipv6_literal(word):
        return [word.lower()]
    return option_hosts(spec) or [spec]  # an all-digit host is an address too: curl 167772165/reset


def _network_hosts(tool, words, found):
    value_opts, address_opts, operands = NETWORK_TOOLS[tool]
    value_opts, address_opts = set(value_opts.split()), set(address_opts.split())
    listen = tool in ('nc', 'ncat', 'netcat') and any(re.fullmatch(r'-[A-Za-z]*l[A-Za-z]*|--listen', w) for w in words)
    seen, skip, i = 0, None, 0
    while i < len(words):
        word = words[i]
        i += 1
        if skip:
            if skip == 'address':
                parts = word.split(':')
                found += [(h, False) for h in (_address(word) if len(parts) < 3 else
                                               [p.strip('[]') for p in parts[2:3] if p and not p.isdigit()])]
            skip = None
            continue
        if word.startswith('--') and '=' in word:
            name, _, value = word.partition('=')
            if name in address_opts:
                found += [(h, False) for h in _address(value)]
            continue
        if word in address_opts:
            skip = 'address'
            continue
        if word in value_opts:
            skip = 'value'
            continue
        if word.startswith('-') and len(word) > 1 and not word.startswith('--') and tool != 'grpcurl':
            for k, letter in enumerate(word[1:], 1):  # a cluster such as -fsSL or -XPOST
                if '-' + letter in value_opts | address_opts:
                    rest = word[k + 1:]
                    if '-' + letter in address_opts and rest:
                        found += [(h, False) for h in _address(rest)]
                    elif not rest:
                        skip = 'address' if '-' + letter in address_opts else 'value'
                    break
            continue
        if word.startswith('-'):
            continue
        if tool in ('http', 'https', 'xh', 'xhs', 'httpie') and seen == 0 and word.upper() in HTTP_METHODS:
            continue  # the method, in any case (xh post ...)
        if operands == 'httpie' and seen:
            # Request items (name=value, Header:value) follow the URL. An option missing from the table above shifts
            # the URL along (http --pretty all POST api.example.com/reset), so a later word that is no request item
            # and is written as a host, an address or host:port counts too.
            if not re.match(r'[^/]*?(?::=|==|=|@)', word) and not re.match(r'[^/:]*:(?!\d)', word):
                found += [(h, False) for h in _address(word) if _dotted_host(h) or numeric_ipv4(h)]
            continue
        seen += 1
        if operands == 'first' and seen > 1:
            # Later operands of nc, telnet, mongosh and the like: an option missing from the table above can shift
            # the host along (nc -P user host 6379), so a later operand that is written as a host counts too.
            if tool not in ('grpcurl',):
                found += [(h, False) for h in _address(word, port_only=True) if _dotted_host(h) or numeric_ipv4(h)]
            continue
        found += [(h, False) for h in _address(word, port_only=listen, httpie=operands == 'httpie')]


def _ssh_option(option, found, depth):
    """An ssh -o option, as Key=Value or Key Value: HostName, ProxyJump and ProxyCommand name where ssh connects."""
    key, _, value = option.strip().partition('=') if '=' in option.split(' ')[0] else option.strip().partition(' ')
    key, value = key.strip().lower(), value.strip()
    if key == 'hostname':
        found.append((value.lower(), True))
    elif key == 'proxyjump':
        found += [(re.sub(r':\d+$', '', p.rpartition('@')[2]).strip('[]').lower(), True)
                  for p in value.split(',') if p.strip() and p.strip().lower() != 'none']
    elif key in ('proxycommand', 'localcommand', 'remotecommand'):
        if key == 'remotecommand':
            found.append((FEED_SSH_COMMAND, False))
        _scan_script(value, found, depth + 1)


def _remote_shell_hosts(tool, words, found, depth):
    """Where an ssh-family command connects: ssh's first operand (and its remote command, read as a command),
    -o HostName/ProxyJump/ProxyCommand, -J, each host:path operand of scp and rsync, and -e/--rsh commands."""
    i, host_seen = 0, False
    while i < len(words):
        word = words[i]
        i += 1
        if tool in ('rsync', 'mosh') and word.startswith('--'):
            name, eq, value = word.partition('=')
            if name in ('--rsh', '--ssh', '--rsync-path') or (not eq and name == '--rsh'):
                if not eq and i < len(words):
                    value, i = words[i], i + 1
                _scan_script(value, found, depth + 1)
            continue
        if word.startswith('-') and len(word) > 1:
            for k, letter in enumerate(word[1:], 1):
                takes = letter in SSH_VALUE_OPTIONS if tool != 'rsync' else letter in 'eBTM'
                if not takes:
                    continue
                value = word[k + 1:]
                if not value and i < len(words):
                    value, i = words[i], i + 1
                if letter == 'o' and tool != 'rsync':
                    _ssh_option(value, found, depth)
                elif letter == 'J' and tool != 'rsync':
                    _ssh_option('ProxyJump=' + value, found, depth)
                elif letter == 'e':
                    if tool == 'rsync':
                        _scan_script(value, found, depth + 1)
                elif letter == 'F' and tool != 'rsync':
                    found.append((UNREADABLE + 'ssh-config', True))  # a config file can point any name anywhere
                elif letter == 'W':
                    found.append((re.sub(r':\d+$', '', value).strip('[]').lower(), True))
                break
            continue
        if tool in ('ssh', 'sftp', 'mosh') and host_seen:
            if tool == 'ssh':  # ssh reads options after the host too; the first other word starts the remote command
                found.append((FEED_SSH_COMMAND, False))
                _scan_script(' '.join(words[i - 1:]), found, depth + 1)
            return
        if URL_START.match(word):
            found += [(h, True) for h in value_hosts(word)]
            host_seen = True
            continue
        spec = word.rpartition('@')[2]
        host = (spec[1:].partition(']')[0] if spec.startswith('[') else spec.partition(':')[0]).lower()
        if tool in ('ssh', 'sftp', 'mosh'):
            found.append((host, True))
            host_seen = True
        elif ':' in spec and not spec.startswith(('/', '.')):
            found.append((host, True))


def _first_program(text):
    """The program a nested script text starts with, past NAME=value assignments; '' for none."""
    for token in text.split():
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', token):
            return os.path.basename(token.strip('\'"'))
    return ''


def _dotted_host(host):
    """A host written as an address or a dotted name: an IPv4 address, an IPv6 address, or a name whose last label
    has a letter and is not a file extension (db.example.com, not seed.sql or 1.2.3)."""
    host = host.strip('[]').rstrip('.').lower()
    if ipv6_literal(host):
        return True
    labels = host.split('.')
    if len(labels) == 4 and all(x.isdigit() for x in labels):
        return True
    return (len(labels) > 1 and all(LABEL.fullmatch(x) for x in labels) and bool(re.search('[a-z]', labels[-1]))
            and labels[-1] not in FILE_EXTENSIONS)


def _literal_hosts(text):
    """Hosts written out in one word of any program, whatever option it belongs to: an IP address (10.0.0.5,
    2001:db8::1), an address or dotted name with a port (db.example.com:5432/app, scott/tiger@db.example.com:1521/x),
    Go's tcp(host:port) and Oracle's @host forms. Each entry of a comma-separated list is read."""
    out = [m.group(1) for m in TCP_ADDRESS.finditer(text)]
    out += [m.group(1) if m.group(1) is not None else m.group(2) for m in ORACLE.finditer(text)]
    for part in text.split(','):
        part = part.strip()
        if ipv6_literal(part):
            out.append(part)
            continue
        if address_path(part):  # 10.0.0.5/reset, [2001:db8::1], 2001:db8::1/reset
            out.append(address_path(part))
            continue
        user = USER_AT_HOST.fullmatch(part)  # scott/tiger@db.example.com/ORCL, u:p@db.example.com/app
        if user and (_dotted_host(user.group(1) or user.group(2)) or numeric_ipv4(user.group(1) or user.group(2))):
            out.append(user.group(1) or user.group(2))
            continue
        match = HOST_PORT.fullmatch(part)
        host = match.group(1) if match else part
        if (match or re.fullmatch(r'[0-9.]+', part)) and (_dotted_host(host) or match and numeric_ipv4(host)):
            out.append(host)
    hosts = []
    for host in out:
        host = host.strip().lower()
        host = host[1:].partition(']')[0] if host.startswith('[') else host
        hosts.append(host if ipv6_literal(host) else re.sub(r':\d*$', '', host).rstrip('.') or CANNOT_READ)
    return hosts


def _dsn_values(text):
    """The host values of the key=value connection strings in text, quoted or not."""
    return [next(g for g in m.groups() if g is not None) for m in DSN_IN_TEXT.finditer(text)]


def _psql_connect(text):
    """Hosts of psql's \\c (\\connect) meta-command: \\c dbname user host port, or \\c with a connection string."""
    hosts = []
    for match in re.finditer(r'\\c(?:onnect)?[ \t]+([^\n\\]*)', text):
        rest = match.group(1).strip()
        if '=' in rest or '://' in rest:
            hosts += value_hosts(rest.strip('\'"'))
            continue
        args = rest.split()
        if len(args) > 2 and args[2] != '-':
            hosts += option_hosts(args[2])
    return hosts


def _data_words(words):
    """Indexes of words that are a network client's request body or header, or an httpie request item
    (name=value, Header:value): data the client sends, not where it connects."""
    data = set()
    for i, word in enumerate(words):
        tool = os.path.basename(word)
        if tool not in NETWORK_TOOLS:
            continue
        operand = None
        httpie = tool in ('http', 'https', 'xh', 'xhs', 'httpie')
        for j in range(i + 1, len(words)):
            other = words[j]
            if httpie and other.startswith('-'):
                if other == '--raw':  # httpie's --form, -f, --json and -j are flags, not options with a body
                    data.add(j + 1)
                elif other.startswith('--raw='):
                    data.add(j)
                continue
            if other in DATA_OPTIONS:
                data.add(j + 1)
            elif other.startswith('--') and other.partition('=')[0] in DATA_OPTIONS:
                data.add(j)
            elif other[:2] in DATA_OPTIONS and len(other) > 2 and not other.startswith('--'):
                data.add(j)
            elif httpie and j - 1 not in data:
                if operand is None and other.upper() not in HTTP_METHODS:
                    operand = j
                elif operand is not None and re.match(r'[^/]*?(?::=|==|=|:|@)', other):
                    data.add(j)
    return data


def _file_name(text):
    """seed.json, notes.md: a name with a file extension (db.acme.pl, three parts with a TLD extension, is a host)."""
    ext = text.rpartition('.')[2].lower()
    return bool(re.fullmatch(r'[A-Za-z0-9_.-]+', text)) and ext in FILE_EXTENSIONS and not (
        ext in TLD_EXTENSIONS and text.count('.') > 1)


def _scan_words(words, found, depth):
    """Hosts one simple command names, as (host, loopback_only) pairs added to found."""
    data = _data_words(words)
    client = any(SHORT_HOST_OPTION.get(os.path.basename(w)) == '-h' for w in words)
    for i, word in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        spaced = bool(re.search(r'\s', word))
        found += [(h, False) for h in _psql_connect(word)]
        for match in re.finditer(r'/dev/(?:tcp|udp)/([^/\s]*)', word):  # bash's > /dev/tcp/host/port
            found.append((match.group(1).lower() or CANNOT_READ, False))
        name, eq, rest = word.partition('=')
        if eq and name.endswith('+') and VAR.fullmatch(name[:-1]):
            name = name[:-1]  # PGHOST+=db.example.com appends to the variable: read as PGHOST=db.example.com
        assignment = bool(eq and VAR.fullmatch(name))
        option = word if word.startswith('-') and not eq else (name if name.startswith('-') else None)
        if (eq and VAR.fullmatch(name) and SETTING_NAME.fullmatch(name) or option and SETTING_OPTION.fullmatch(option)) \
                and production_word(rest if eq else (nxt or '')):
            found.append((PRODUCTION_SETTING, False))  # RAILS_ENV=production, --env=production, --context prod-cluster
        if i in data:
            continue  # curl -d '{"url":"https://example.com"}': a body, not a destination
        if assignment and not HOST_NAME.fullmatch(name):
            # NAME=value, with or without whitespace in a quoted value (DSN="host=db.example.com dbname=x",
            # URL=" postgres://..."): read as run.env values are, except that a file name is a file
            # (FIXTURES=seed.json) and names that hold a module, path or locale (DJANGO_SETTINGS_MODULE, LANG) read
            # only literal hosts.
            if NOT_HOST_NAME.fullmatch(name) or _file_name(rest):
                found += [(h, False) for part in rest.split() for h in _literal_hosts(part)]
            else:  # ARGS="--file seed.sql": a file name among other words is a file too
                found += [(h, False) for h in value_hosts(' '.join(t for t in rest.split() if not _file_name(t))
                                                          if spaced else rest)]
        elif not spaced:
            if eq and option and HINT_OPTION.fullmatch(option):
                found += [(h, False) for h in value_hosts(rest) or (option_hosts(rest) if _host_like(rest, True) else [])]
            else:
                found += [(h, False) for h in _literal_hosts(rest if eq and option else word)]
        if not eq and option and HINT_OPTION.fullmatch(option) and nxt is not None and i + 1 not in data:
            found += [(h, False) for h in value_hosts(nxt) or (option_hosts(nxt) if _host_like(nxt, True) else [])]
        # A URL anywhere in a word, unless the word is prose or SQL with spaces and the URL is only inside it.
        if not spaced:
            for match in URL_START.finditer(word):
                found += [(h, False) for h in value_hosts(word[match.start():])]
            match = NO_SCHEME.match(word)
            if match:  # ./seed ://db.example.com:5432/x, --url=://...: a scheme that was an empty variable
                found += [(h, False) for h in value_hosts('http://' + word[match.end():]) or [CANNOT_READ]]
        else:
            lead = re.match(r'(?:-{0,2}[A-Za-z_][A-Za-z0-9_-]*\+?=)?', word).end()
            if URL_START.match(word, lead) or re.match(r'(?i)jdbc:', word[lead:]):
                found += [(h, False) for h in value_hosts(word[lead:])]
        found += [(h, False) for value in _dsn_values(word) for h in option_hosts(value)]
        if eq and (HOST_FLAG.fullmatch(name) or HOST_NAME.fullmatch(name)):
            found += [(h, False) for h in option_hosts(rest)]
        elif HOST_FLAG.fullmatch(word) and word != '-h' and nxt is not None:
            found += [(h, False) for h in option_hosts(nxt)]
        elif word == '-h' and nxt is not None and _host_like(nxt):
            found += [(h, False) for h in option_hosts(nxt)]
        elif word.startswith('-h') and not word.startswith('--') and _host_like(word[2:]):
            found += [(h, False) for h in option_hosts(word[2:])]
        program = os.path.basename(word)
        program = {'slogin': 'ssh', 'autossh': 'ssh'}.get(program, program)  # ssh under another name
        later = words[i + 1:]
        if program in SHORT_HOST_OPTION:
            flag = SHORT_HOST_OPTION[program]
            for j, other in enumerate(later):
                nxt_word = later[j + 1] if j + 1 < len(later) else None
                if other == flag and nxt_word is not None:
                    found += [(h, False) for h in option_hosts(nxt_word)]
                elif other.startswith(flag) and len(other) > 2:
                    found += [(h, False) for h in option_hosts(other[2:])]
                elif flag == '-h' and re.fullmatch(r'-[A-Za-z0-9]*?h.*', other, re.S):
                    # getopt clusters: psql -Xh db.example.com, mysql -Bhdb.example.com. A letter before h may take
                    # a value instead (psql -vschema=public), so the value counts when it looks like a host; a
                    # single-label name is local either way.
                    value = other[other.index('h') + 1:] or nxt_word
                    if value is not None and _host_like(value, True):
                        found += [(h, False) for h in option_hosts(value)]
                elif re.fullmatch(r'--ho(?:s(?:t)?)?(?:=.*)?', other, re.S):
                    # getopt_long takes an unambiguous prefix: psql --ho=db.example.com, --hos db.example.com
                    name, eq, value = other.partition('=')
                    if eq:
                        found += [(h, False) for h in option_hosts(value)]
                    elif nxt_word is not None:
                        found += [(h, False) for h in option_hosts(nxt_word)]
        if program in NETWORK_TOOLS:
            _network_hosts(program, later, found)
        if program in REMOTE_SHELLS:
            _remote_shell_hosts(program, later, found, depth)
        if program == 'socat':
            for other in later:
                match = SOCAT_ADDRESS.match(other)
                if not match:
                    continue
                kind, spec = match.group(1).lower(), match.group(2)
                if kind in ('exec', 'system'):
                    _scan_script(spec, found, depth + 1)
                else:
                    parts = spec.split(',')[0].split(':')
                    names = parts[:2] if kind.startswith(('proxy', 'socks')) else parts[:1]
                    found += [(h.strip('[]').lower(), False) for h in names if h and not h.isdigit()]
        if program in SHELLS:
            for j, other in enumerate(later):  # bash -c SCRIPT, bash -ec SCRIPT, su user -c SCRIPT
                if re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', other) or other == '--command':
                    script = next((w for w in later[j + 1:] if not w.startswith('-')), None)
                    if script is not None:
                        _scan_script(script, found, depth + 1)
                    break
        if program in ('trap', 'alias'):  # trap 'CMD' EXIT, alias x='CMD': the command runs later in this shell
            for other in later:
                if not other.startswith('-'):
                    _scan_script(other.partition('=')[2] if program == 'alias' else other, found, depth + 1)
        if program == 'eval':
            found.append((FEED_EVAL, False))
            if later:
                _scan_script(' '.join(later), found, depth + 1)
        if program == 'sudo' and _sudo_shell(later):
            found.append((FEED_SUDO_SHELL, False))
        if _libpq_backslash(word, words[i - 1] if i else None, client):
            found.append((BACKSLASH_HOST, False))
        if program == 'env':
            for j, other in enumerate(later):
                if other in ('-S', '--split-string') and j + 1 < len(later):
                    _scan_script(later[j + 1], found, depth + 1)
                elif other.startswith(('-S', '--split-string=')) and other not in ('-S', '--split-string'):
                    _scan_script(other.partition('=')[2] if other.startswith('--') else other[2:], found, depth + 1)
        if spaced and _first_program(word) in (SHELLS | REMOTE_SHELLS | set(NETWORK_TOOLS) | set(SHORT_HOST_OPTION)
                                               | {'socat', 'eval', 'env', 'sudo', 'exec', 'nohup', 'timeout', 'xargs',
                                                  'watch', 'docker', 'kubectl'}):
            _scan_script(word, found, depth + 1)  # a command handed over as one word: watch 'curl ...'


def _sudo_shell(words):
    """Whether sudo's options (the words after sudo) ask for a shell: -s, -i, --shell, --login, also in a cluster
    such as -Ei or -su; the value of -u, -g, -C, -D, -p, -r, -t, -T, -U is skipped."""
    k = 0
    while k < len(words) and words[k].startswith('-') and words[k] != '--':
        option = words[k]
        k += 1
        if option.startswith('--'):
            name, eq, _ = option.partition('=')
            if name in ('--shell', '--login'):
                return True
            if not eq and name in ('--user', '--group', '--close-from', '--chdir', '--prompt', '--role', '--type',
                                   '--command-timeout', '--other-user', '--host'):
                k += 1
            continue
        for j, letter in enumerate(option[1:], 1):
            if letter in 'si':
                return True
            if letter in 'ugCDprtTU':
                k += 0 if option[j + 1:] else 1
                break
    return False


def _libpq_backslash(word, prev, client):
    """A backslash in a host value: host= or hostaddr= in a libpq connection string (quoted or not), which libpq
    unescapes, the value of -h of a client listed with -h (client), of a --host option, or of a *HOST variable. SQL Server forms
    (Server=host\\instance, sqlcmd -S, (localdb)\\X) keep their backslash."""
    if '\\' not in word:
        return False
    if any('\\' in (m.group(1) or m.group(2) or m.group(3) or '') for m in LIBPQ_HOST.finditer(word)):
        return True
    host_option = r'(?i)--?[a-z0-9_-]*host(?:name|addr)?'
    if prev is not None and (client and re.fullmatch(r'-[A-Za-z]*h', prev) or re.fullmatch(host_option, prev)):
        return True
    name = word.partition('=')[0]
    return bool((client and re.match(r'-[A-Za-z]*h.', word)) or re.fullmatch(host_option, name)
                or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:HOST|HOSTNAME|HOSTADDR)', name))


def _scan_script(text, found, depth=0):
    if depth > 8:
        found.append((UNREADABLE + 'nested', True))
        return
    commands, nested, data = _shell_read(text, [], [])
    if _EXPANSION['commands'] is not None:
        _EXPANSION['commands'].extend(commands)
    for words in commands:
        _scan_words(words, found, depth)
    for script in nested:
        if script == STDIN_SCRIPT or script.startswith(FEEDS):
            found.append((script, False))
            continue
        _scan_script(script, found, depth + 1)
    for body in data:  # a here-document a client reads (psql <<SQL): only connection strings and \c in it count
        found += [(h, False) for value in _dsn_values(body) for h in option_hosts(value)]
        found += [(h, False) for h in _psql_connect(body)]


def _expand_variables(word):
    """An argument-array element with $NAME, ${NAME} and ${NAME:-default} expanded as a shell would, an unknown
    variable as empty: the array is run without a shell, but the same text must not hide a host either way."""
    out, i, nested = [], 0, []
    while i < len(word):
        if word[i] == '$':
            i, part = _dollar(word, i, nested)
            out.append(part)
        else:
            out.append(word[i])
            i += 1
    return ''.join(out)


def step_variables(run, env, label=None):
    """The values a data step's environment gives variables: the CT_ names ct-env gives the command with this label,
    and the child environment (the base names and the run.env names); a base or run.env name that is not set there
    is unset (None)."""
    names = [n for n in (run.get('env') if isinstance(run.get('env'), list) else []) if isinstance(n, str)]
    return {**STEP_KNOWN.get(label, {}), **dict.fromkeys(BASE_ENV + tuple(names)), **(env or {})}


def _brace_words(word, limit=64):
    """The words bash's brace expansion makes of word (PG{HOST,} -> PGHOST, PG), or None past limit words."""
    out, todo = [], [word]
    while todo:
        text = todo.pop()
        for match in re.finditer(r'\{([^{}]*)\}', text):
            body = match.group(1)
            seq = re.fullmatch(r'(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?', body)
            if ',' in body:
                parts = body.split(',')
            elif seq and seq.group(1).lstrip('-').isdigit() == seq.group(2).lstrip('-').isdigit():
                a, b = seq.group(1), seq.group(2)
                if a.lstrip('-').isdigit():
                    a, b = int(a), int(b)
                    if abs(b - a) > limit:
                        return None
                    parts = [str(x) for x in range(min(a, b), max(a, b) + 1)]
                else:
                    parts = [chr(x) for x in range(min(ord(a), ord(b)), max(ord(a), ord(b)) + 1)]
            else:
                continue
            todo += [text[:match.start()] + part + text[match.end():] for part in parts]
            break
        else:
            out.append(text)
        if len(out) + len(todo) > limit:
            return None
    return out


def _names_set(commands, names):
    """What the shell commands may set: (the names among names that any word mentions, outside an expansion of
    them; the names a command sets other than by NAME=value, among names and DESTINATION_NAME; whether a command
    runs a file in its own shell or names a variable by a glob, so that it may set any name). Words are read after
    quote removal and brace expansion, so read -r D\\B, printf -v 'PG''HOST' and printf -v PG{HOST,} name DB and
    PGHOST."""
    mentioned, other, sourced = set(), set(), False
    mention = {n: re.compile(r'(?<![\w$])(?<!\$\{)(?:-[A-Za-z]*)?' + re.escape(n) + r'(?!\w)') for n in names}
    for words in commands:
        programs = {os.path.basename(w) for w in words}
        nameref = bool(programs & {'declare', 'typeset', 'local'}) and any(
            re.fullmatch(r'-[A-Za-z]*n[A-Za-z]*', w) for w in words)
        exports = bool(words) and words[0] in ('export', 'readonly')
        # A builtin that sets the variable an operand names, or arithmetic: (( PGHOST = 167772165 ))
        setter = bool(programs & SETTERS) or any(re.fullmatch(r'[-+*/%&|^<>]*=.*', w, re.S) for w in words)
        for k, word in enumerate(words):
            prev = words[k - 1] if k else None
            if word == 'source' or word == '.' and (prev is None or prev in COMMAND_PREFIX or re.fullmatch(
                    r'[A-Za-z_][A-Za-z0-9_]*\+?=.*', prev, re.S)):
                sourced = True
            variants = _brace_words(word)
            if variants is None:
                mentioned |= set(names)
                sourced = True
                continue
            for text in variants:
                plain = re.match(r'([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?\+?=', text)
                if plain:  # NAME=value: its value is read as an inline assignment, unless it is a nameref or an element
                    if plain.group(1) in names:
                        mentioned.add(plain.group(1))
                    if nameref or plain.group(2):
                        other.add(plain.group(1))
                    text = text[plain.end():]
                if not (exports and not plain and text in names):  # export PGHOST keeps the value it has
                    mentioned |= {n for n, pattern in mention.items() if pattern.search(text)}
                fd = re.fullmatch(r'\{([A-Za-z_][A-Za-z0-9_]*)\}', text)
                if fd:  # exec {NAME}>file sets NAME
                    other.add(fd.group(1))
                if not (setter or nameref):
                    continue
                # read NAME, printf -vNAME, read -aNAME, mapfile -t NAME[0], declare -n R=NAME
                starts = [0] + [j for j in range(2, len(text)) if re.fullmatch(r'-[A-Za-z]+', text[:j])]
                for j in starts:  # the longest name that is one: -vPGHOST is PGHOST, not HOST
                    match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)(?:\[.*\])?', text[j:], re.S)
                    if match and (match.group(1) in names or DESTINATION_NAME.fullmatch(match.group(1))):
                        if not (exports and j == 0 and not plain):
                            other.add(match.group(1))
                        break
                if re.fullmatch(r'(?:-[A-Za-z]*)?[A-Za-z0-9_*?\[\]!]*[*?\[][A-Za-z0-9_*?\[\]!]*', text):
                    sourced = True  # read PG*: a glob that may name any variable
    return mentioned, other, sourced


def command_hosts(value, known=None):
    """[(host, loopback_only)] a run: command names. loopback_only marks where ssh and its family connect.
    known: variable values as in step_variables. A string runs through bash, so every expansion in it whose value
    is not known (a variable not in known, $0, $1, $@, $(...), `...`, $((...))) is an entry UNRESOLVED + the
    expansion, never local. A known name that the command may set (H=..., read H, printf -v 'H', for H in, a file
    it sources) is not known. A variable the command sets other than by NAME=value, which a client may read from
    the environment (a run.env name or a destination name such as PGHOST or DATABASE_URL), is an entry SETS + the
    name, and a file run in the command's own shell (source, .) is SOURCED: neither is ever local. An argument
    array is not expanded by anything: it is read as written, and again with known variables expanded and unknown
    ones empty; a script in it handed to a shell (sh -c '...') is read as a string."""
    known = dict(known or {})
    settable = set(known) | {n for n in SHELL_KNOWN if VAR.fullmatch(n)} | {'IFS'}
    exported = {n for n in known if n not in BASE_ENV}
    removed = set()
    while True:  # until no further name is found set: a removed name's expansion may hide fewer words
        found, unresolved, commands = _command_hosts(value, known, removed)
        mentioned, other, sourced = _names_set(commands, settable)
        unknown = settable if sourced else mentioned
        if unknown <= removed:
            break
        removed |= unknown
    found += [(SETS + name, False) for name in sorted(other) if name in exported or DESTINATION_NAME.fullmatch(name)]
    found += [(SOURCED, False)] if sourced else []
    found += [(UNRESOLVED + token, False) for token in dict.fromkeys(unresolved)]
    return [(re.sub(r':\d*$', '', h) if not h.startswith('[') and h.count(':') == 1 else h, strict) for h, strict in found]


def _command_hosts(value, known, removed):
    """(hosts, unresolved expansions, the simple commands read as shell code) of one scan with these known values,
    where the names in removed are not known."""
    found, unresolved, commands, saved = [], [], [], dict(_EXPANSION)
    _EXPANSION.update(known={k: v for k, v in known.items() if k not in removed}, unresolved=unresolved,
                      commands=commands, removed=removed, ifs='IFS' in removed)
    try:
        if isinstance(value, str):
            _scan_script(value, found)
        elif isinstance(value, list):
            words = [x for x in value if isinstance(x, str)]
            _scan_words(words, found, 0)
            if any('$' in x for x in words):
                _EXPANSION.update(unresolved=None, commands=None)
                _scan_words([_expand_variables(x) if '$' in x else x for x in words], found, 0)
    finally:
        _EXPANSION.update(saved)
    return found, unresolved, commands


def unresolved_expansions(value, known=None):
    """The expansions in a data command whose value this check cannot know, such as $NAME or $(...), in order."""
    return [h[len(UNRESOLVED):] for h, _ in command_hosts(value, known) if h.startswith(UNRESOLVED)]


def _all_local(hosts):
    return all(UNREADABLE not in h and (loopback_host(h) if strict else local_host(h)) for h, strict in hosts)


def command_is_local(value, known=None):
    return _all_local(command_hosts(value, known))


def env_value_hosts(name, value):
    """Hosts of a run.env value, read the same way as the inline assignment NAME=value in a data command: a
    host variable (NAME ends in HOST, HOSTNAME, HOSTADDR, SERVER or _ADDR) as the value of a host option, so an
    integer or short dotted address (PGHOST=167772165, PGHOST=10.1) is read there too; any other as value_hosts."""
    return option_hosts(value) if HOST_NAME.fullmatch(name) else value_hosts(value)


def data_commands(run, args):
    """[(label, command)] for the run: commands an action changes data with; None for actions that change none."""
    def block(key):
        return run.get(key) if isinstance(run.get(key), dict) else {}
    action, verb = args.action, getattr(args, 'verb', None)
    if action in ('seed', 'reset'):
        return [(f'run.{action}', run.get(action)), ('run.reset_check', run.get('reset_check'))]
    if action == 'prove':
        return ([(f'run.{k}', run.get(k)) for k in ('seed', 'reset', 'dirty', 'reset_check')]
                + [('run.clock.set', block('clock').get('set'))])
    if action == 'job':
        return [(f'run.jobs.{args.name}', block('jobs').get(args.name))]
    if action == 'clock' and verb != 'now':
        return [('run.clock.set', block('clock').get('set'))]
    if action == 'snapshot' and verb == 'restore':
        return [('run.snapshot.restore', block('snapshot').get('restore'))]
    return None


def check_data_step(entry, name, run, args, env=None, passed=()):
    """Refuse an action that changes data on a read_only target, whose commands name a host that is not this
    machine or a local container, or whose run.env values point at one. Nothing on the target (confirmed_by,
    remote_dependencies) makes a remote host acceptable for a data step. The refusal names the command or the
    variable, never the host or the value."""
    commands = data_commands(run, args)
    if commands is None:
        return
    what = args.action + (f' {args.verb}' if getattr(args, 'verb', None) else '')
    if entry.get('read_only') not in (None, False):
        raise EnvError(f'refusing {what}: target {name} is marked read_only, and {what} changes data')
    commands = [(label, value) for label, value in commands if value not in (None, '', [])]
    scans = {label: command_hosts(value, step_variables(run, env, label)) for label, value in commands}
    production = [label for label, _ in commands if any(h == PRODUCTION_SETTING for h, _ in scans[label])]
    if production:
        raise EnvError(f'refusing {what}: {", ".join(production)} selects an environment whose name reads as production '
                       'or staging (such as RAILS_ENV=production, --env=production or --context prod-cluster). '
                       'Run data steps with the local test settings')
    sourced = [label for label, _ in commands if any(h == SOURCED for h, _ in scans[label])]
    if sourced:
        raise EnvError(
            f'refusing {what}: {", ".join(sourced)} runs a file in its own shell (source FILE or . FILE), or names a '
            'variable by a glob, so it may set any variable, and the check cannot prove that every host the command '
            'reaches is this machine or a local container. Run the file as a command of its own (bash FILE), or write '
            'the values into the command or list their names under run.env')
    piped = [label for label, _ in commands if any(h == STDIN_SCRIPT for h, _ in scans[label])]
    if piped:
        raise EnvError(
            f'refusing {what}: {", ".join(piped)} pipes the output of a program into a shell (such as gen | bash), so the '
            'script the shell runs is not known before the command runs, and the check cannot prove that every host it '
            'reaches is this machine or a local container. Write the script into a file and run it as a command of its '
            'own (bash FILE), or write the commands into the step')
    for label, _ in commands:
        tokens = list(dict.fromkeys(h[len(UNRESOLVED):] for h, _ in scans[label] if h.startswith(UNRESOLVED)))
        if tokens:
            raise EnvError(
                f'refusing {what}: {label} names a host or a value this check cannot read: it expands '
                f'{", ".join(tokens)}, whose value is not known before the command runs, so the check cannot prove that '
                'every host the command reaches is this machine or a local container. Write the value into the '
                'command, or, for a variable, list its name under run.env: ct-env then passes it to the step and checks the value it has (a host off this machine is still refused). '
                'A variable set inside the command, $0, $1, $@, $PWD, $(...), `...` and $((...)) are never resolved, '
                'and neither is an unquoted variable when the command changes IFS (quote it: "$NAME")')
        names = [h[len(SETS):] for h, _ in scans[label] if h.startswith(SETS)]
        if names:
            raise EnvError(
                f'refusing {what}: {label} sets {", ".join(names)} other than by NAME=value (read, printf -v, for, '
                'mapfile, getopts, declare -n, unset, an array element or arithmetic), so the value a program reads from '
                'it is not known before the command runs. Write NAME=value with the value in the command, or set it '
                'in the environment and list its name under run.env: ct-env then checks the value it has')
    remote = [label for label, _ in commands if not _all_local(
        [(h, strict) for h, strict in scans[label] if not h.startswith(FEEDS) and h != BACKSLASH_HOST])]
    if remote:
        raise EnvError(f'refusing {what}: {", ".join(remote)} names a host that is not this machine or a local container, '
                       'or a connection this check cannot read. ct-env changes data only through local services, and no target field (confirmed_by, '
                       'remote_dependencies) makes a host written into a command local. Point the command at a local service')
    for label, _ in commands:
        constructs = list(dict.fromkeys(h[len(FEEDS):] for h, _ in scans[label] if h.startswith(FEEDS)))
        if constructs:
            raise EnvError(
                f'refusing {what}: {label} feeds text to a shell or interpreter at run time: {"; ".join(constructs)}. '
                'ct-env refuses every such form in a data command, whatever the text says, as it cannot read what '
                'the shell or interpreter will run. To allow it, put the script or input in a file in the project and '
                'run that file as a command of its own (bash seed.sh, psql -h localhost -f seed.sql, python3 seed.py), '
                'or write the commands into the step')
        if any(h == BACKSLASH_HOST for h, _ in scans[label]):
            raise EnvError(
                f'refusing {what}: {label} writes a backslash escape inside a host value (host=..., hostaddr=..., -h, '
                '--host or a *HOST variable). libpq removes a backslash in a connection string, so the host it '
                'connects to is not the text the check reads. To allow it, write the host without a backslash')
    remote = [var for var in passed if not all(local_host(h) for h in env_value_hosts(var, env[var]))]
    if remote:
        raise EnvError(f'refusing {what}: {", ".join(remote)} (from run.env) points at a host that is not this machine or '
                       f'a local container (or at one this check cannot read), and {what} changes data. remote_dependencies lets up use a remote sandbox '
                       'service; it never lets a data step run against one. Point it at a local service')


def check_destinations(entry, name, env, passed):
    """Refuse run.env values that point at a non-local host, naming the variable only, never the value."""
    declared = entry.get('remote_dependencies') or []
    if not isinstance(declared, list) or not all(isinstance(n, str) and VAR.fullmatch(n) for n in declared):
        raise EnvError(f'target {name} remote_dependencies must be a list of environment variable NAMES')
    refused, production = [], []
    for var in passed:
        hosts = env_value_hosts(var, env[var])
        if all(local_host(h) for h in hosts):
            continue
        if any(production_word(h) for h in hosts):
            production.append(var)
        elif var in declared:
            say(f'remote dependency (declared): {var}')
        else:
            refused.append(var)
    if production:
        raise EnvError(f'refusing: {", ".join(production)} (from run.env) points at a host whose name reads as production '
                       'or staging. ct-env seeds and resets data, and remote_dependencies does not cover such a host')
    if refused:
        raise EnvError(f'refusing: {", ".join(refused)} (from run.env) points at a host that is not this machine or a local '
                       'container, or names a connection this check cannot read. ct-env seeds and resets data, so the stack must use local services. Point it at a local '
                       f'service, or, if a human approved this remote test sandbox, list the name under remote_dependencies: '
                       f'on target {name} (up only: a data step never runs against it)')


def local_target(registry, name):
    if not SAFE.fullmatch(name):
        raise EnvError('target name must be letters, digits, _ or -')
    word = production_word(name)
    if word:
        raise EnvError(f'refusing target {name}: its name reads as a production or shared environment ({word}); '
                       'ct-env builds and resets a local disposable stack only')
    entry = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == name), None)
    if entry is None:
        raise EnvError(f'no target named {name} under targets: in flows.yaml')
    if not entry.get('confirmed_by'):
        raise EnvError(f'target {name} needs confirmed_by: who or what checked that it is a test target')
    if entry.get('data') != 'writable-test':
        raise EnvError(f'target {name} needs data: writable-test; ct-env resets data and will not touch anything else')
    run = registry.get('run')
    if not isinstance(run, dict):
        raise EnvError('flows.yaml has no run: block')
    url, port = loopback_url(run.get('base_url'), 'run.base_url')
    if entry.get('url'):
        _, target_port = loopback_url(entry['url'], f'target {name} url')
        if target_port != port:
            raise EnvError(f'target {name} url and run.base_url use different ports')
    return entry, run, url, port


# ---- commands, environment, processes ------------------------------------------

def command_of(run, key):
    """(argv, via_bash) for run.<key>, or None when it is not declared."""
    value = run.get(key)
    if value in (None, '', []):
        return None
    if isinstance(value, str):
        if not shutil.which('bash'):
            raise EnvError(f'run.{key} is a string and needs bash on PATH; use an argument array instead')
        # Data steps stop at the first failing line: `drop_db; seed_db` must not pass when drop_db fails.
        return ['bash'] + (['-e', '-o', 'pipefail'] if key in DATA_STEPS else []) + ['-c', value], True
    if isinstance(value, list) and all(isinstance(x, str) and x for x in value):
        return list(value), False
    raise EnvError(f'run.{key} must be a string or an array of strings')


def stop_command(run):
    """run.stop as a command only when it is an argument array. A string may be a description such as
    "stop the process started by boot", so it is never guessed at or passed to a shell."""
    if isinstance(run.get('stop'), str):
        return None
    return command_of(run, 'stop')


def var_state(name):
    """'set', 'empty' or 'unset'. CI gives a secret it cannot provide (a fork's pull request) as an
    empty string, so an empty value is never reported or checked as set."""
    return 'unset' if name not in os.environ else ('set' if os.environ[name] else 'empty')


def child_env(run, base_url):
    """(child environment, allow-listed names with a value, allow-listed names unset or empty).
    An empty value is still copied, as the shell has it; it is only not counted as set."""
    names = run.get('env') or []
    if not isinstance(names, list) or not all(isinstance(n, str) and VAR.fullmatch(n) for n in names):
        raise EnvError('run.env must be a list of environment variable NAMES')
    env = {k: os.environ[k] for k in BASE_ENV if k in os.environ}
    env.update({n: os.environ[n] for n in names if n in os.environ})
    env['CT_BASE_URL'] = base_url
    return env, [n for n in names if var_state(n) == 'set'], [n for n in names if var_state(n) != 'set']


def ps(field, pid):
    result = subprocess.run(['ps', '-o', field + '=', '-p', str(pid)], capture_output=True, text=True,
                            env={**os.environ, 'LC_ALL': 'C'})
    return result.stdout.strip() if result.returncode == 0 else ''


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not ps('stat', pid).startswith('Z')


def group_state(state):
    """'ours' only when the recorded process group is provably the one up started."""
    pid, pgid = state['pid'], state['pgid']
    if pid_alive(pid):
        try:
            same = bool(state.get('proc_start')) and ps('lstart', pid) == state['proc_start'] and os.getpgid(pid) == pgid
        except ProcessLookupError:
            return 'gone'
        return 'ours' if same else 'foreign'
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return 'gone'
    except PermissionError:
        return 'foreign'
    return 'ours'


def stop_group(state, grace, proc=None):
    """SIGTERM, then SIGKILL, the group up started. Never signals a group it cannot prove is its own."""
    for sig, limit in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        if group_state(state) != 'ours':
            return
        try:
            os.killpg(state['pgid'], sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.time() + limit
        while time.time() < deadline:
            if proc:
                proc.poll()
            if group_state(state) != 'ours':
                return
            time.sleep(0.1)
    if proc:
        proc.poll()
    if group_state(state) == 'ours':
        raise EnvError(f'process group {state["pgid"]} did not stop; stop it by hand')


def port_open(port):
    """True if something listens on the port: it accepts a connection, or the address cannot be bound."""
    for host in ('127.0.0.1', '::1'):
        try:
            socket.create_connection((host, port), timeout=0.5).close()
            return True
        except OSError:
            pass
        try:
            with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((host, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
    return False


def tail(path, lines=15):
    try:
        return redact('\n'.join(Path(path).read_text(errors='replace').splitlines()[-lines:]))
    except OSError:
        return ''


# ---- health checks ---------------------------------------------------------------

class LoopbackRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to a loopback URL; a health check never makes a request off the machine."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(urljoin(req.full_url, newurl))
        if target.scheme not in ('http', 'https') or target.hostname not in LOOPBACK:
            raise EnvError(f'redirect to a host that is not this machine ({target.hostname}) was not followed')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_service(service, base_url, default):
    """(ok, detail) for one `{name, check}` entry. Checks are `GET /path` or `TCP host:port`, loopback only."""
    check = str(service.get('check') or '').strip()
    kind, _, target = check.partition(' ')
    if kind.upper() == 'TCP':
        host, _, port = target.strip().rpartition(':')
        if host not in LOOPBACK or not port.isdigit():
            raise EnvError(f'service {service.get("name")}: TCP check needs localhost:PORT')
        try:
            socket.create_connection((host, int(port)), timeout=2).close()
            return True, 'connected'
        except OSError as exc:
            return False, str(exc)
    if kind.upper() == 'GET':
        path = target.strip()
    elif check.startswith('/'):
        path = check
    else:
        path = ''
    if not path:
        raise EnvError(f'service {service.get("name")}: check must be "GET /path" or "TCP localhost:PORT"')
    if path.startswith('/'):
        url = base_url.rstrip('/') + path
    else:
        loopback_url(path, f'service {service.get("name")} check')
        url = path
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LoopbackRedirects(),
                                         urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    try:
        code = opener.open(url, timeout=2).status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (OSError, ValueError) as exc:
        return False, str(exc)
    return (code < 500 if default else 200 <= code < 400), f'HTTP {code}'


class Stack:
    def __init__(self, root, name):
        self.root, self.name = root, name
        self.registry = read_registry(root)
        self.target, self.run, _, self.port = local_target(self.registry, name)
        self.base_url = self.run['base_url']
        self.dir = root / '.clickthrough/runs/env'
        self.state_path = self.dir / (name + '.json')
        self.data_path = self.dir / (name + '-data.json')
        self.exits = {}

    def check_destinations(self):
        env, passed, _ = child_env(self.run, self.base_url)
        check_destinations(self.target, self.name, env, passed)

    def check_data_step(self, args):
        env, passed, _ = child_env(self.run, self.base_url)
        check_data_step(self.target, self.name, self.run, args, env, passed)

    def prepare(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def log(self, key):
        return self.dir / f'{self.name}-{key}.log'

    def rel(self, path):
        return str(path.relative_to(self.root))

    def read_state(self):
        try:
            state = json.loads(self.state_path.read_text())
            int(state['pid']), int(state['pgid'])
            return state
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def read_data(self):
        """The last seed or reset: {step, at, exit, verified}, or None if none was recorded."""
        try:
            return json.loads(self.data_path.read_text())
        except (OSError, ValueError):
            return None

    def lock(self):
        self.prepare()
        handle = open(self.dir / (self.name + '.lock'), 'a')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise EnvError('a ct-parallel batch or another ct-env command is using this target; '
                           'run this again when it has finished')
        return handle

    def services(self):
        services = self.run.get('services') or []
        if not isinstance(services, list) or not all(isinstance(s, dict) and s.get('check') for s in services):
            raise EnvError('each run.services entry needs a check, for example {name: api, check: "GET /health"}')
        return services or [{'name': 'base_url', 'check': 'GET /'}], not services

    def checks(self):
        services, default = self.services()
        out = []
        for s in services:
            ok, detail = check_service(s, self.base_url, default)
            out.append({'name': s.get('name') or s['check'], 'check': s['check'], 'ok': ok, 'detail': detail})
        return out

    def spawn(self, key, argv, via_bash, env, stdout):
        if via_bash:
            say(f'note: run.{key} is a string, so it runs through {" ".join(argv[:-1])}')
        try:
            return subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            raise EnvError(f'run.{key} could not start ({exc})')

    def step(self, key, timeout):
        cmd = command_of(self.run, key)
        if cmd is None:
            raise EnvError(f'run.{key} is not declared in flows.yaml; ct-env will not skip it. Declare a command'
                           + (' (or have every flow create its own fresh data and say so in the report)' if key == 'reset' else ''))
        env, _, _ = child_env(self.run, self.base_url)
        timeout = timeout or STEP_TIMEOUT[key]
        log = self.log(key)
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            proc = self.spawn(key, *cmd, env, stream)
            code, leftover = None, False
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # Also on Ctrl-C, and for anything the step left running in its group after it exited.
                try:
                    os.killpg(proc.pid, 0)
                    leftover = code is not None
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                proc.wait()
        self.exits[key] = code
        if code is None:
            raise EnvError(f'run.{key} exceeded {timeout}s and its process group was stopped; log: {self.rel(log)}')
        if leftover:
            say(f'note: run.{key} left processes running in its process group; they were stopped')
        if code:
            raise EnvError(f'run.{key} exited {code}; log: {self.rel(log)}\n{tail(log)}')
        say(f'{key}: ok (log: {self.rel(log)})')

    def status(self):
        state = self.read_state()
        base = {'target': self.name, 'base_url': self.base_url, 'data': self.read_data()}
        if not state:
            return {**base, 'up': False, 'healthy': False,
                    'note': 'up has not started anything' + ('; port is in use by a process this tool did not start' if port_open(self.port) else '')}
        owner = group_state(state)
        checks = self.checks()
        result = {**base, 'up': True, 'pid': state['pid'], 'log': state['log'], 'started_at': state['started_at'],
                  'services': checks, 'healthy': all(c['ok'] for c in checks)}
        if state.get('boot_detached'):
            result['process'] = 'detached (ownership cannot be proven)'
        elif owner == 'ours':
            result['process'] = 'running'
        else:
            # A foreground boot that is gone means the stack is gone, whatever answers on the port now.
            # A record without boot_detached (older ct-env) is treated the same way.
            result.update(process='exited', healthy=False, note='the process up started has exited' + (
                '; the port is answered by something ct-env did not start' if port_open(self.port) else ''))
        return result


# ---- subcommands -------------------------------------------------------------------

def cmd_up(stack, args):
    stack.check_destinations()
    state = stack.read_state()
    if state:
        current = stack.status()
        if current['healthy']:
            how = 'boot detached, so ownership cannot be proven' if state.get('boot_detached') else 'started by ct-env'
            say(f'already up ({how}, pid {state["pid"]}); nothing to do')
            return 0
        if current['process'] == 'exited' and port_open(stack.port):
            raise EnvError(f'the process up started has exited and port {stack.port} is answered by something ct-env '
                           'did not start; it will not adopt or stop it. Stop it yourself, then run down and up')
        raise EnvError('an earlier up left a record but the stack is not healthy; run down first')
    boot = command_of(stack.run, 'boot')
    if boot is None:
        raise EnvError('run.boot is not declared in flows.yaml')
    if port_open(stack.port):
        raise EnvError(f'port {stack.port} is already in use by a process ct-env did not start; it will not adopt or stop it. '
                       'Stop it yourself or change run.base_url')
    env, passed, missing = child_env(stack.run, stack.base_url)
    say('child environment: minimal + ' + (', '.join(passed) or 'no allow-listed variables')
        + ('; allow-listed but unset or empty in this shell: '
           + ', '.join(f'{n} ({var_state(n)})' for n in missing) if missing else ''))
    install = command_of(stack.run, 'install')
    if install:
        marker = stack.dir / (stack.name + '-installed.json')
        digest = hashlib.sha256(json.dumps(install).encode()).hexdigest()
        done = None
        try:
            done = json.loads(marker.read_text()).get('install_sha256')
        except (OSError, ValueError, AttributeError):
            pass
        if done == digest and not args.reinstall:
            say('install: skipped, already run for this command (use --reinstall to run again)')
        else:
            stack.step('install', args.timeout)
            atomic_json(marker, {'install_sha256': digest})
    log = stack.log('boot')
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        proc = stack.spawn('boot', *boot, env, stream)
    state = {'target': stack.name, 'pid': proc.pid, 'pgid': proc.pid, 'proc_start': ps('lstart', proc.pid),
             'started_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'log': stack.rel(log), 'base_url': stack.base_url,
             'via_bash': boot[1]}
    atomic_json(stack.state_path, state)
    try:
        wait_healthy(stack, proc, args.wait)
    except BaseException:
        stop_group(state, 10, proc)
        stack.state_path.unlink()
        raise
    # boot exited 0 before the checks passed: daemons serve, and a later answer on the port cannot be tied to boot.
    state['boot_detached'] = proc.poll() is not None
    atomic_json(stack.state_path, state)
    if state['boot_detached']:
        say('note: run.boot exited and left daemons serving; status cannot prove later answers come from them')
    say(f'up: healthy at {stack.base_url} (pid {proc.pid}, log {state["log"]})')
    return 0


def wait_healthy(stack, proc, wait):
    deadline = time.time() + wait
    failing = []
    while True:
        code = proc.poll()
        if code:
            raise EnvError(f'run.boot exited {code} before the stack was ready; log: {stack.rel(stack.log("boot"))}\n{tail(stack.log("boot"))}')
        failing = [c for c in stack.checks() if not c['ok']]
        if not failing:
            return
        if time.time() >= deadline:
            what = '; '.join(f'{c["name"]} ({c["check"]}): {c["detail"]}' for c in failing)
            raise EnvError(f'not healthy after {wait}s: {what}. Boot log: {stack.rel(stack.log("boot"))}\n{tail(stack.log("boot"))}')
        time.sleep(0.25)


def cmd_down(stack, args):
    ct_env_clock.down_note(sys.modules[__name__], stack)
    state = stack.read_state()
    if not state:
        say(f'nothing to stop: ct-env has not started anything for target {stack.name}')
        return 0
    owner = group_state(state)
    if owner == 'ours':
        stop_group(state, args.timeout or 10)
        say(f'stopped process group {state["pgid"]}')
    elif owner == 'foreign':
        say(f'recorded pid {state["pid"]} now belongs to a process ct-env did not start; leaving it alone')
    else:
        say('the process up started has already exited')
    failure = None
    value = stack.run.get('stop')
    if isinstance(value, str) and value.strip():
        say(f'run.stop was not run: it is text, not an argument array ({value!r}). '
            'down stopped the process group up started; to run a stop command, write run.stop as an array, '
            'for example [docker, compose, down]')
    else:
        try:
            if stop_command(stack.run):
                stack.step('stop', args.timeout)
        except EnvError as exc:
            failure = exc
    # The group up started is stopped, so the record is cleared even when run.stop failed:
    # a stuck record would block every later down and up.
    stack.state_path.unlink()
    if failure:
        raise EnvError(f'down stopped the process group up started and cleared its record, but run.stop failed: {failure}')
    if port_open(stack.port):
        raise EnvError(f'stopped, but port {stack.port} still answers: something left the process group (a daemon?). '
                       'Declare run.stop as a command that stops it')
    say('down: stopped, port is free')
    return 0


def cmd_status(stack, args):
    result = stack.status()
    for ext in EXTENSIONS:
        result.update(ext.status(sys.modules[__name__], stack) if hasattr(ext, 'status') else {})
    say(json.dumps(result, indent=2))
    return 0 if result['healthy'] else 1


def reset_check_of(run):
    """run.reset_check as an argument array, None when it is not declared; raises when it is malformed."""
    check = run.get('reset_check')
    if check in (None, '', []):  # empty counts as not declared, as in command_of; the shipped flows.yaml has []
        return None
    if not (isinstance(check, list) and all(isinstance(x, str) and x for x in check)):
        raise EnvError('run.reset_check must be an argument array, for example [node, clickthrough-tests/stack/check-seeded.js]')
    return check


def cmd_step(key):
    def run(stack, args):
        check = reset_check_of(stack.run)
        stack.check_destinations()
        if command_of(stack.run, key) is None:
            stack.step(key, args.timeout)  # raises: the step is not declared, so nothing ran and nothing is recorded
        verified = False
        try:
            stack.step(key, args.timeout)
            if key == 'reset' and stack.read_state():
                bad = [c for c in stack.checks() if not c['ok']]
                if bad:
                    raise EnvError('reset ran but the stack is not healthy afterwards: ' + ', '.join(c['name'] for c in bad))
            if check:
                try:
                    stack.step('reset_check', args.timeout)
                except EnvError as exc:
                    raise EnvError(f'{key} exited 0 but the data check failed, so the data is not in the seeded state: {exc}')
                verified = True
            else:
                verified = None
                say('data state not verified: declare run.reset_check, a command that exits 0 only when the data is seeded')
        finally:
            atomic_json(stack.data_path, {'step': key, 'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                                          'exit': stack.exits.get(key), 'verified': verified})
        return 0
    return run


def names_in(text):
    found = re.findall(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?', text) + re.findall(r'\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b', text)
    return list(dict.fromkeys(found))


def persona_names(registry, name):
    """[(persona, variable NAMES)] for each persona: names in its env list, its auth hint and the target's accounts."""
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == name), {})
    accounts = target.get('accounts') if isinstance(target.get('accounts'), dict) else {}
    out = []
    for p in registry.get('personas') or []:
        if not isinstance(p, dict):
            continue
        hint = str(p.get('auth') or '')
        names = list(p.get('env') or []) if isinstance(p.get('env'), list) else []
        names += names_in(hint)
        for role in (str(p.get('name', '')).lower(), str(p.get('id', '')).lower()):
            if role in accounts and isinstance(accounts[role], str) and VAR.fullmatch(accounts[role]):
                names.append(accounts[role])
        out.append((p, [n for n in dict.fromkeys(names) if isinstance(n, str) and VAR.fullmatch(n)]))
    return out


def cmd_personas(root, name, check=False):
    registry = read_registry(root)
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    passed = [n for n in run.get('env') or [] if isinstance(n, str)] if isinstance(run.get('env'), list) else []
    problems = []
    personas = registry.get('personas') or []
    if not personas:
        say('no personas declared in flows.yaml')
        return 0
    say('Environment variable NAMES only; values are never printed. "set" means present in this shell with a value; '
        '"empty" counts as not set.')
    for p, names in persona_names(registry, name):
        hint = str(p.get('auth') or '')
        say(f'{p.get("id")}  {p.get("name", "")}  goal: {p.get("goal", "")}')
        say('    auth: ' + hint_text(hint, names + passed))
        if names:
            say('    env:  ' + ', '.join(f'{n} ({var_state(n)})' for n in names))
        outside = [n for n in names if n not in passed]
        if outside:
            say('    not passed to seed/boot: add it to run.env: ' + ', '.join(outside))
        if not names:
            problems.append(f'{p.get("id")} names no environment variable')
        problems += [f'{p.get("id")}: {n} is {"empty" if var_state(n) == "empty" else "not set"}'
                     for n in names if var_state(n) != 'set']
        problems += [f'{p.get("id")}: {n} is not in run.env' for n in outside]
    if check and problems:
        say('personas --check failed: ' + '; '.join(problems))
        return 1
    return 0


def hint_text(hint, names):
    """The auth hint, unless it looks like it carries a credential."""
    if not hint:
        return '(none declared)'
    for n in names:
        value = os.environ.get(n, '')
        if len(value) >= 4:
            hint = hint.replace(value, f'<value of {n}>')
    risky = redact(hint) != hint
    for match in CREDENTIAL.finditer(hint):
        word = match.group(1).strip('.,;')
        if not (word.startswith('$') or VAR.fullmatch(word) and (word.isupper() and '_' in word or word.lower() in FILLER)):
            risky = True
    if risky:
        return '(hint withheld: it looks like it contains a credential; name the environment variable that holds it instead)'
    return hint


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--target', default='local')
    parser.add_argument('--timeout', type=float, help='seconds allowed for the step (defaults: install 600, seed 120, reset 120, stop 30)')
    subs = parser.add_subparsers(dest='action', required=True)
    up = subs.add_parser('up')
    up.add_argument('--wait', type=float, default=60, help='seconds to wait for every service check (default 60)')
    up.add_argument('--reinstall', action='store_true', help='run run.install even if it already ran')
    for name in ('seed', 'reset', 'down', 'status'):
        subs.add_parser(name)
    personas = subs.add_parser('personas')
    personas.add_argument('--check', action='store_true',
                          help='exit 1 if a persona names no variable, or a named variable is unset or not in run.env')
    for ext in EXTENSIONS:
        ext.register(subs)
    args = parser.parse_args()
    if (args.timeout is not None and args.timeout <= 0) or (args.action == 'up' and args.wait <= 0):
        raise EnvError('timeouts must be positive')
    root = Path(args.project).resolve()
    if args.action == 'personas':
        return cmd_personas(root, args.target, args.check)
    # accounts, snapshot, clock, job, prove: the lock is taken here only, never again inside them.
    ext = next((e for e in EXTENSIONS if args.action in e.COMMANDS), None)
    if ext and ext.mode(args) == 'no-stack':
        return ext.handle(sys.modules[__name__], root, None, args)
    stack = Stack(root, args.target)
    stack.check_data_step(args)
    if args.action == 'status':
        return cmd_status(stack, args)
    if ext and ext.mode(args) == 'no-lock':
        return ext.handle(sys.modules[__name__], root, stack, args)
    handlers = {'up': cmd_up, 'down': cmd_down, 'seed': cmd_step('seed'), 'reset': cmd_step('reset')}
    if ext:
        handlers[args.action] = lambda stack, args: ext.handle(sys.modules[__name__], root, stack, args)
    lock = stack.lock()
    try:
        return handlers[args.action](stack, args)
    finally:
        lock.close()


def interrupt_on_stop_signals():
    """Make SIGTERM and a closed terminal (SIGHUP) stop the way Ctrl-C does: each step runs in its own
    process group, so left to their defaults they would kill only ct-env and the step would run on. A
    signal ignored on entry (nohup) stays ignored, and only the first one interrupts, so a second
    cannot stop the cleanup."""
    stopping = []

    def stop(signum, frame):
        if not stopping:
            stopping.append(signum)
            raise KeyboardInterrupt

    for name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, stop)


if __name__ == '__main__':
    interrupt_on_stop_signals()
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('Clickthrough ct-env: interrupted; the running step was stopped', file=sys.stderr)
        sys.exit(130)
    except (EnvError, ValueError, OSError, yaml.YAMLError) as exc:
        sys.exit('Clickthrough ct-env: ' + str(exc))
