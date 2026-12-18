"""Configured browser checks. Results are scoped checks, never release approval."""
import argparse
from datetime import datetime, timezone
import fnmatch
import functools
import hashlib
import html
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote, quote_plus, urljoin, urlparse
import uuid
import tempfile
import shutil


IMPACTS = ('minor', 'moderate', 'serious', 'critical')
METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')
REQUEST_FAULTS = ('fail_request', 'drop_response', 'delay_request', 'error_response')
FAULT_FIELDS = {'offline': {'expect_errors'}, 'online': set(), 'clear_faults': set(),
                'fail_request': {'method', 'path', 'expect_errors', 'times'},
                'drop_response': {'method', 'path', 'expect_errors', 'times'},
                'delay_request': {'method', 'path', 'ms', 'expect_errors', 'times'},
                'error_response': {'method', 'path', 'status', 'expect_errors', 'times'}, 'accessibility': {'impact'}}
# Statuses error_response may inject: the server or a proxy in front of it having a bad moment.
ERROR_STATUSES = (408, 429, 500, 502, 503, 504)
MAX_FAULT_TIMES = 10
ASSERTIONS = ('text', 'count', 'usable', 'accessibility', 'denied', 'focused', 'fits')
ERROR_KINDS = ('pageerror', 'console', 'network', 'http')
# How Chromium, the only browser this runner launches, reports a request it cancelled. A navigation that replaces the
# document cancels that document's requests this way, but so does the app aborting a fetch itself.
CANCELLED = 'net::ERR_ABORTED'
# Steps that navigate the page themselves. Only a navigation begun during one of these explains a cancelled request. A
# click is not one: a link it follows cannot be told apart from a navigation the app's click handler starts, which can
# cancel the app's own save (the lost-save bug).
NAVIGATIONS = ('goto', 'reload', 'back', 'forward')
# Optional on assertion steps: passed through to CT_ASSERTIONS_FILE so a receipt can cover cases and checks.
ID_FIELDS = ('case_ids', 'check_ids')
MAX_DELAY_MS = 10000
# Multi-user journeys: each named actor gets its own browser context (cookies, storage, clock).
DEFAULT_ACTOR = 'user'
MAX_ACTORS = 5
ACTOR_STEPS = ('goto', 'fill', 'click', 'reload', 'text', 'count', 'usable', 'accessibility', 'denied',
               'clock_install', 'clock_advance', 'press', 'focused', 'submit_twice',
               'back', 'forward', 'clear_cookies', 'save_cookies', 'restore_cookies', 'select', 'upload', 'fits')
STEP_FIELDS = {'denied': {'path', 'method', 'status', 'redirect_to', 'selector', 'value', 'absent_text', 'body'},
               'together': {'steps', 'expect_status'}, 'clock_install': {'time'}, 'clock_advance': {'by'},
               'press': {'key', 'times'}, 'focused': {'selector'}, 'submit_twice': {'selector', 'expect_status'},
               'back': set(), 'forward': set(), 'clear_cookies': {'name'}, 'save_cookies': {'label'},
               'restore_cookies': {'label'}, 'select': {'selector', 'value'}, 'upload': {'selector', 'files'}, 'fits': set()}
SECRET_NOTE = ('A value read from the environment (value_env) is typed into the page but is not written to the '
               'configuration, step log, events or report. A Playwright trace would store it, so that actor\'s trace '
               'stops at the first such step: the trace file holds the steps before it, and the steps from it on are '
               'recorded by screenshots, video, events and the step log only. Screenshots and video can show the value '
               'if the field displays it: password fields are masked by the browser, text fields are not. A field that '
               'matches a sensitive selector (password, email, card and one-time-code fields, data-ct-sensitive and '
               'the sensitive_selectors of .clickthrough/config.yaml) is blurred in the video and masked in '
               'screenshots: docs/video.md.')
MAX_VIEWPORTS = 4
FITS_SCRIPT = '() => ({content: document.documentElement.scrollWidth, viewport: document.documentElement.clientWidth})'
# Playwright refuses in-memory uploads above 50 MB in total; larger files need a fixture path.
MAX_UPLOAD_BYTES = 50_000_000
MAX_UPLOAD_FILES = 5
UPLOAD_PATTERN = b'Clickthrough synthetic upload. '
COOKIE_LABEL = 'default'
COOKIE_NOTE = ('Cookie steps act on the browser only. clear_cookies simulates the browser losing its session; the '
               'server-side session is unchanged. restore_cookies puts back cookies saved earlier in the same journey, '
               'to show whether the server still accepts them. Saved cookies are held in memory and are not written to '
               'the step log, events or summary; the trace and video of a journey can still show cookies.')
# Keyboard steps press named keys only; text is entered with fill.
KEY = (r'((Shift|Control|Alt|Meta)\+){0,3}(Tab|Enter|Space|Escape|ArrowUp|ArrowDown|ArrowLeft|ArrowRight|Home|End|PageUp|'
       r'PageDown|Backspace|Delete|[A-Za-z0-9])')
MAX_PRESSES = 50
KEYBOARD_NOTE = ('Keyboard steps show that the listed keys reached and operated the listed controls in this journey. '
                 'They are not a keyboard-accessibility audit: focus visibility, focus traps elsewhere and screen '
                 'reader behaviour need a person.')
SUBMIT_NOTE = ('Duplicate submit: two real clicks on the same control, back to back, as a double click. What the app '
               'does with the second one depends on timing in this run, so the later count or text check decides the '
               'result, not the step itself.')
# A named sign-in, run once per started app; its cookies and storage are reused by every journey that names it.
SESSION_STEPS = ('goto', 'fill', 'click', 'press', 'text', 'count', 'usable', 'focused')
SESSION_PREFIX = 'session.'     # evidence folder; flow IDs cannot contain a dot
MAX_SESSIONS = 5
SESSION_NOTE = ('Signed in once per run and reused: the cookies and storage after these steps were copied, in memory only, '
                'into each journey that names this session. A journey that signs out or changes the account ends the '
                'shared server session for the journeys after it.')
RACE_NOTE = ('Best-effort ordering, not a guaranteed race: the prepared clicks are released one after another, '
             'in the listed order, as fast as the browser driver allows. The server may still handle them in any order '
             'or one at a time, so a pass shows what happened in this run only.')
CLOCK_NOTE = ('Clock steps move the BROWSER clock only (Date, timers and performance in the page). '
              'The server clock, server-side session expiry and server-rendered dates are not affected.')
BROWSER_CLOCK_ONLY = 'browser clock only'
MAX_ADVANCE_MS = 400 * 24 * 3600 * 1000
UNITS_MS = {'ms': 1, 's': 1000, 'm': 60000, 'h': 3600000, 'd': 86400000}
# axe-core is vendored (MPL-2.0, see vendor/axe-core.LICENSE) and checked against this hash before every use.
AXE_VERSION = '4.10.3'
AXE_SHA256 = '880970c081707360e64f34cea25ff91892f5bc95675b0776925b9709dd8a68bb'
AXE_NOTE = 'Automated checks cover only part of accessibility. A clean result does not mean the page is accessible.'
# A GET denial checks absent_text in every same-origin response body it saw, up to this many bytes each.
MAX_DENIAL_BODY = 2 * 1024 * 1024
# Statuses of a page's own fetch/XHR calls that are part of a correct denial (a single-page app asking its API).
API_DENIAL_STATUSES = (401, 403, 404)


# Video and screenshot privacy (docs/video.md). Before each step a style sheet that blurs these elements is put in
# every actor's page, and a script added to the browser context puts it in every new document (frames too) as soon
# as it starts, so the recording is blurred while it is made, never afterwards. Screenshots mask the same elements.
# A project adds CSS selectors under sensitive_selectors in .clickthrough/config.yaml.
# [data-ct-was-password] is set by the blur script on a field that was a password field and is not any more (a
# show-password button), so its text stays blurred. '[data-ct-sensitive] *' covers what is inside a marked element;
# for one that has no box of its own (display: contents), which a filter on the element itself would not reach, the
# blur script also marks it (data-ct-boxless) and the boxes that paint what it shows, its shadow root and slots
# included, or the element that holds its text (data-ct-blur-host).
SENSITIVE_DEFAULTS = ('input[type="password" i]', 'input[type="email" i]', '[autocomplete*="cc-" i]',
                      '[autocomplete~="email" i]', '[autocomplete~="one-time-code" i]', '[data-ct-sensitive]',
                      '[data-ct-sensitive] *', '[data-ct-was-password]')
SENSITIVE_CONFIG = '.clickthrough/config.yaml'
SENSITIVE_KEYS = ('sensitive_selectors',)
MAX_SENSITIVE = 50
BLUR_STYLE = 'filter: blur(14px) !important;'
TIMELINE = 'timeline.json'
# The capture timeline of a journey (docs/capture-timeline.md): its step and failure markers. Not TIMELINE, the
# video's step timeline (docs/video.md), which a journey recorded on video writes next to it.
CAPTURE_TIMELINE = 'capture-timeline.json'
# The name of the function the blur script calls to tell the runner that the blur lapsed in a page (the sheet had
# to be put back, or a sensitive element was found unblurred), with the page's time. The runner exposes it to every
# page of the context, so a lapse is known even when the page navigates away before the next check.
BLUR_REPORT = '__ctBlurReport'
TIMELINE_NOTE = ('Offsets are milliseconds from the moment the actor\'s page was opened, which is when Playwright starts '
                 'that video, measured on the runner\'s clock: expect them to be off by a few frames. A step\'s window '
                 'runs from just before it starts to just after it ends, before its screenshot. "blurred" is true when '
                 'the blur style was in the page and its shadow roots, every sensitive element found there was blurred '
                 'before and after the step, and the page reported no lapse (the style removed and put back, an '
                 'element seen unblurred, or a shadow root found late) since the check before. blur.final_check is '
                 'true when the check of every page just before its context closed (the end of its video) passed and no '
                 'lapse was reported after it. The result of each step comes from the step log; '
                 'the video and this file are evidence of what the browser showed, never a result of their own.')
# One function for both uses: the context's init script (every new document), and the call before and after each
# step, which also reports selectors the browser cannot read and sensitive elements that are not blurred.
# Run as the init script it keeps the style in place for the life of the document: a page that replaces its own
# style sheets (document.adoptedStyleSheets = [...], as Lit and theme code do) keeps the blur sheet, every shadow
# root the page attaches gets it too, a field that stops being a password field is marked, a subtree the page inserts
# and the whole page before each frame are searched for open shadow roots (declarative ones, setHTMLUnsafe), a
# sensitive element with no box (display: contents) has what it paints (shadow root and slots too) blurred through the
# boxes that paint it, and before
# each frame the sheet is put back if it was removed some other way; that is reported as a lapse, never hidden, and
# so is a shadow root that only the check before or after a step finds.
BLUR_SCRIPT = r'''(args) => {
  const key = Symbol.for('clickthrough.sensitive-blur');
  const report = (kind, detail) => {
    try {
      const send = window[args.report];
      if (typeof send === 'function') send(Object.assign({kind, at: Date.now()}, detail || {}));
    } catch (error) {}
  };
  let state = document[key];
  const fresh = !state;
  if (fresh) {
    const invalid = [];
    for (const selector of args.selectors) {
      try { document.querySelector(selector); } catch (error) { invalid.push(selector); }
    }
    const valid = args.selectors.filter(s => !invalid.includes(s));
    const sheet = new CSSStyleSheet();
    // [data-ct-boxless] * and [data-ct-blur-host]: what a sensitive element with no box of its own (display:
    // contents) shows, which a filter on the element itself never reaches (see boxless below).
    sheet.replaceSync([...valid, '[data-ct-boxless] *', '[data-ct-blur-host]']
      .map(s => s + ' { ' + args.style + ' }').join('\n'));
    const radius = /blur\(\s*([\d.]+)px/.exec(args.style);
    state = {sheet, invalid, valid, roots: [], known: new WeakSet(), restored: 0, unblurred: 0, last: 0, ready: false,
             radius: radius ? Number(radius[1]) : 1, hosts: new Set(), closed: new WeakMap()};
    Object.defineProperty(document, key, {value: state});
  }
  const holder = (root) => (root.nodeType === 9 ? root : root.ownerDocument);
  const watch = (root) => {
    // A field that was a password field stays blurred after a show-password button makes it a text field. And a
    // subtree the page inserts is searched for shadow roots it already holds (setHTMLUnsafe, a parsed declarative
    // shadow root), in the microtask after the insertion, so before the next frame is painted.
    new MutationObserver((records) => {
      let changed = false;
      for (const record of records) {
        if (record.type === 'childList') {
          for (const node of record.addedNodes) reach(node);
          changed = true;
        } else if (record.attributeName !== 'type') {
          changed = true;
        } else if (String(record.oldValue).toLowerCase() === 'password' && record.target.setAttribute) {
          record.target.setAttribute('data-ct-was-password', '');
        }
      }
      // An element inserted, or a class or style changed, can leave a sensitive element without a box: its text
      // gets a blurred box before the next frame is painted.
      if (changed) boxless();
    }).observe(root, {attributes: true, attributeFilter: ['type', 'class', 'style'], attributeOldValue: true,
                      childList: true, subtree: true});
  };
  const adopt = (root) => {
    if (!state.known.has(root)) {
      state.known.add(root);
      state.roots.push(root);
      try { watch(root); } catch (error) {}
    }
    if (root.adoptedStyleSheets.includes(state.sheet)) return 0;
    root.adoptedStyleSheets = [...root.adoptedStyleSheets, state.sheet];
    return 1;
  };
  // Every open shadow root in node and below it (nested ones too) gets the sheet; returns how many were new.
  const reach = (node) => {
    let added = 0;
    if (!node || (node.nodeType !== 1 && node.nodeType !== 9 && node.nodeType !== 11)) return added;
    const queue = [node];
    while (queue.length) {
      const current = queue.pop();
      const elements = current.nodeType === 1 ? [current, ...current.querySelectorAll('*')] : current.querySelectorAll('*');
      for (const element of elements) {
        const shadow = element.shadowRoot;
        if (shadow && !state.known.has(shadow)) {
          adopt(shadow);
          added += 1;
          queue.push(shadow);
        }
      }
    }
    return added;
  };
  // Run in every frame before it is painted, so a shadow root no insertion announced (a declarative shadow root the
  // parser attaches while the page streams in) is blurred before it is ever shown.
  const discover = () => {
    let added = 0;
    for (let i = 0; i < state.roots.length; i += 1) added += reach(state.roots[i]);
    return added;
  };
  const live = (root) => root.nodeType === 9 || !!(root.host && root.host.isConnected);
  // Blurred at least as much as the blur style asks (a page rule of blur(0px) does not count).
  const strong = (filter) => {
    let most = -1;
    for (const match of String(filter).matchAll(/blur\(\s*([\d.]+)px/g)) most = Math.max(most, Number(match[1]));
    return most >= state.radius;
  };
  const contents = (element) => getComputedStyle(element).display === 'contents';
  // The flat tree (what is painted where): a shadow host shows its shadow root (an open one, or a closed one the
  // page attached after this script ran), not its own children; a slot shows the nodes assigned to it, or its own
  // children when none are; an assigned node is painted in its slot.
  const shadowOf = (element) => element.shadowRoot || state.closed.get(element) || null;
  const flatChildren = (element) => {
    const shadow = shadowOf(element);
    if (shadow) return shadow.childNodes;
    if (element.localName === 'slot' && typeof element.assignedNodes === 'function') {
      const assigned = element.assignedNodes();
      if (assigned.length) return assigned;
    }
    return element.childNodes;
  };
  const flatParent = (node) => node.assignedSlot || node.parentElement || (node.parentNode && node.parentNode.host) || null;
  // The nearest element that has a box and paints element's content (across slots and shadow roots), or null.
  const boxOf = (element) => {
    let node = element;
    for (;;) {
      node = flatParent(node);
      if (!node || !contents(node)) return node;
    }
  };
  const generated = (element) => ['::before', '::after'].some((pseudo) => {
    const content = getComputedStyle(element, pseudo).content;
    return !!content && content !== 'none' && content !== 'normal' && content !== '""' && content !== "''";
  });
  // What a sensitive element with no box of its own (display: contents) paints, walked through the flat tree:
  // boxes, the elements that have a box and are painted right in it (through display: contents elements, slots and
  // shadow roots), each of which a filter on it blurs whole; and text, whether text (also ::before / ::after
  // content) or anything this script cannot see into (a custom element without a shadow root it knows: it may hold
  // a closed one the page's HTML declared) is painted right in it, so that only a filter on the nearest element that
  // has a box (boxOf) blurs it.
  const paints = (element) => {
    const boxes = [];
    let text = false;
    const seen = new Set();
    const walk = (node) => {
      if (seen.has(node)) return;
      seen.add(node);
      if (generated(node)) text = true;
      if (!shadowOf(node) && node.localName.includes('-')) text = true;
      for (const child of flatChildren(node)) {
        if (child.nodeType === 3) {
          if (child.data.trim()) text = true;
        } else if (child.nodeType === 1) {
          if (contents(child)) walk(child);
          else boxes.push(child);
        }
      }
    };
    walk(element);
    return {boxes, text};
  };
  // A sensitive element with display: contents has no box, so a filter on it has no effect. What it paints is
  // blurred all the same: each box in it is marked [data-ct-blur-host] (blurred whole, in whatever tree it is: a
  // shadow root, or the light tree a slot shows), and so is the nearest element that has a box when text is painted
  // right in it. It is marked data-ct-boxless too. Returns how many marks are new.
  const boxless = () => {
    let added = 0;
    const hosts = new Set();
    const selector = state.valid.join(', ');
    if (!selector) return added;
    try {
      for (const root of state.roots) {
        if (!live(root)) continue;
        for (const element of root.querySelectorAll(selector)) {
          if (!contents(element)) continue;
          if (!element.hasAttribute('data-ct-boxless')) {
            element.setAttribute('data-ct-boxless', '');
            added += 1;
          }
          const {boxes, text} = paints(element);
          for (const box of boxes) hosts.add(box);
          const host = text && boxOf(element);
          if (host) hosts.add(host);
        }
      }
    } catch (error) {
      return added;
    }
    for (const host of hosts) {
      if (!host.hasAttribute('data-ct-blur-host')) {
        host.setAttribute('data-ct-blur-host', '');
        added += 1;
      }
    }
    for (const host of state.hosts) {
      if (!hosts.has(host)) host.removeAttribute('data-ct-blur-host');
    }
    state.hosts = hosts;
    return added;
  };
  // Whether what element paints is blurred: its own filter, or for an element with no box, that of each box it
  // paints and, when it paints text, of the nearest element with a box (none: not blurred).
  const covered = (element) => {
    if (!contents(element)) return strong(getComputedStyle(element).filter);
    const {boxes, text} = paints(element);
    if (!boxes.every((box) => strong(getComputedStyle(box).filter))) return false;
    if (!text) return true;
    const host = boxOf(element);
    return !!host && strong(getComputedStyle(host).filter);
  };
  const count = () => {
    let found = 0, unblurred = 0;
    for (const root of state.roots) {
      if (!live(root)) continue;
      for (const selector of state.valid) {
        for (const element of root.querySelectorAll(selector)) {
          found += 1;
          if (!covered(element)) unblurred += 1;
        }
      }
    }
    return {found, unblurred};
  };
  const ensure = () => {
    let missing = 0;
    for (const root of state.roots) {
      try { missing += adopt(root); } catch (error) {}
    }
    return missing;
  };
  if (fresh) {
    adopt(document);
    for (const proto of [Document.prototype, ShadowRoot.prototype]) {
      const own = Object.getOwnPropertyDescriptor(proto, 'adoptedStyleSheets');
      if (!own || !own.set || own.set[key]) continue;
      const set = function (sheets) {
        const mine = holder(this) && holder(this)[key];
        let list = Array.from(sheets);
        if (mine && mine.roots.includes(this) && !list.includes(mine.sheet)) list = [...list, mine.sheet];
        return own.set.call(this, list);
      };
      set[key] = true;
      Object.defineProperty(proto, 'adoptedStyleSheets', Object.assign({}, own, {set}));
    }
    const attach = Element.prototype.attachShadow;
    if (attach && !attach[key]) {
      const attachShadow = function (...rest) {
        const root = attach.apply(this, rest);
        const mine = holder(root) && holder(root)[key];
        if (mine === state) {
          state.closed.set(this, root);
          try { adopt(root); } catch (error) {}
        }
        return root;
      };
      attachShadow[key] = true;
      Element.prototype.attachShadow = attachShadow;
    }
    const tick = (now) => {
      try {
        discover();
        boxless();
        const missing = ensure();
        if (missing) {
          state.restored += missing;
          report('restored', {count: missing});
        }
        if (!state.ready) {
          state.ready = true;
          report('ready');
        }
        if (now - state.last > 200) {
          state.last = now;
          const seen = count().unblurred;
          if (seen && seen !== state.unblurred) report('unblurred', {count: seen});
          state.unblurred = seen;
        }
      } catch (error) {}
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }
  if (!args.check) return {invalid: state.invalid, found: 0, unblurred: 0, restored: state.restored};
  const finish = () => {
    let restored = state.restored;
    const missing = ensure();
    if (missing && !fresh) {
      state.restored += missing;
      restored = state.restored;
      report('restored', {count: missing});
    }
    // A shadow root found only now was missed by the check in each frame, so it may have been painted unblurred:
    // a lapse, reported and never hidden.
    const late = discover() + boxless();
    if (late && !fresh) {
      state.restored += late;
      restored = state.restored;
      report('late', {count: late});
    }
    // A document the init script never reached was not blurred until now (about:blank holds nothing to blur).
    if (fresh && document.URL !== 'about:blank') restored += 1;
    const {found, unblurred} = count();
    return {invalid: state.invalid, found, unblurred, restored};
  };
  if (fresh) return finish();
  // Wait for the next frame (at most 100 ms), whose check runs first: what is new since is then really late.
  return new Promise((resolve, reject) => {
    let done = false;
    const go = () => {
      if (done) return;
      done = true;
      try { resolve(finish()); } catch (error) { reject(error); }
    };
    requestAnimationFrame(go);
    setTimeout(go, 100);
  });
}'''


def check_selectors(values, where):
    """The extra sensitive selectors as a list of strings, or ValueError naming where they came from. They go into a
    style sheet as CSS selectors, so text that could end a rule is refused."""
    if not isinstance(values, list) or len(values) > MAX_SENSITIVE or not all(
            isinstance(v, str) and v.strip() and len(v) <= 500 for v in values):
        raise ValueError(f'{where}: sensitive_selectors must be a list of at most {MAX_SENSITIVE} CSS selectors (strings '
                         'of at most 500 characters)')
    for value in values:
        if any(mark in value for mark in ('{', '}', ';', '/*', '<')):
            raise ValueError(f'{where}: sensitive selector {value!r} is not a CSS selector (it contains {{, }}, ;, /* or <)')
    return [v.strip() for v in values]


def sensitive_config(root):
    """The extra selectors listed in .clickthrough/config.yaml (none when the file is absent)."""
    path = Path(root) / SENSITIVE_CONFIG
    if not path.is_file():
        return []
    text = path.read_text(encoding='utf-8')
    try:
        import yaml
    except ImportError:
        yaml = None
    try:
        data = yaml.safe_load(text) if yaml else json.loads(text)    # JSON is YAML: readable without PyYAML
    except ValueError as exc:
        raise ValueError(f'{SENSITIVE_CONFIG} could not be read: {exc}'
                         + ('' if yaml else ' (without PyYAML only JSON can be read: python3 -m pip install PyYAML)'))
    except Exception as exc:
        raise ValueError(f'{SENSITIVE_CONFIG} is not valid YAML: {exc}')
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ValueError(f'{SENSITIVE_CONFIG} must be a mapping, such as sensitive_selectors: ["#account-number"]')
    unknown = sorted(str(k) for k in data if k not in SENSITIVE_KEYS)
    if unknown:
        raise ValueError(f'{SENSITIVE_CONFIG}: unknown key {unknown[0]!r}; the keys it takes are: ' + ', '.join(SENSITIVE_KEYS))
    return check_selectors(data.get('sensitive_selectors', []), SENSITIVE_CONFIG)


def sensitive_selectors(extra=()):
    """The defaults, then the project's own, each once."""
    return list(dict.fromkeys([*SENSITIVE_DEFAULTS, *extra]))


def blur_args(selectors, check):
    return {'selectors': list(selectors), 'style': BLUR_STYLE, 'check': check, 'report': BLUR_REPORT}


def blur_init_script(selectors):
    return f'({BLUR_SCRIPT})({json.dumps(blur_args(selectors, False))});'


def apply_blur(page, selectors):
    """Put the blur style back in the page if it is missing, and say whether every sensitive element there (and in
    its shadow roots) is blurred. Returns (blurred, found, invalid selectors); blurred is False whenever the page could
    not be asked, and when the style had to be put back in this document at any time (the page went without it)."""
    for attempt in (1, 2):
        try:
            answer = page.evaluate(BLUR_SCRIPT, blur_args(selectors, True))
            blurred = not answer['unblurred'] and not answer['invalid'] and not answer.get('restored', 1)
            return blurred, answer['found'], answer['invalid']
        except Exception:
            if attempt == 2:
                return False, 0, []
            try:
                page.wait_for_load_state('domcontentloaded')    # a navigation was under way
            except Exception:
                return False, 0, []


def blur_all(actors, selectors):
    """(every actor's page is blurred, sensitive elements found in them)."""
    blurred, found = True, 0
    for _, page in actors.values():
        ok, count, _ = apply_blur(page, selectors)
        blurred, found = blurred and ok, found + count
    return blurred, found


def mask_locators(page, selectors):
    """The screenshot mask: the same elements the video blurs."""
    return [page.locator(selector) for selector in selectors]


MASK_ATTEMPTS = 5


def masked_screenshot(page, path, selectors):
    """A full-page screenshot with the sensitive elements masked. Finding them fails while a frame is navigating
    (a click that opens a page that redirects again), so the page is given time to settle, a few times; a screenshot
    is never taken without the mask."""
    for attempt in range(1, MASK_ATTEMPTS + 1):
        try:
            return page.screenshot(path=path, full_page=True, mask=mask_locators(page, selectors))
        except Exception as exc:
            if 'navigation' not in str(exc).lower() or attempt == MASK_ATTEMPTS:
                raise
            try:
                page.wait_for_load_state('load')
                page.wait_for_timeout(100 * attempt)
            except Exception:
                pass


class VideoTimeline:
    """Where each step of a journey is in its videos (one per actor), with its action and result. Written to
    timeline.json next to the videos and hashed with the other evidence, so an edit shows."""

    def __init__(self, selectors):
        self.selectors, self.opened, self.windows = list(selectors), {}, {}
        self.lapses, self.counted = [], 0
        self.final = None

    def video_started(self, actor):
        self.opened[actor] = time.monotonic()

    def report(self, actor, message):
        """What the blur script in an actor's page reports (BLUR_REPORT): a lapse is kept, whatever page sent it."""
        if isinstance(message, dict) and message.get('kind') in ('restored', 'unblurred', 'late'):
            self.lapses.append({'actor': actor, 'kind': message['kind']})

    def lapsed(self):
        """Whether a page reported a lapse since the last check (each check before or after a step asks once)."""
        new, self.counted = len(self.lapses) > self.counted, len(self.lapses)
        return new

    def begin(self, step, blurred):
        self.windows[step] = {'start': time.monotonic(), 'blurred': blurred and not self.lapsed(), 'found': 0}

    def end(self, step, blurred, found=0):
        window = self.windows.get(step)
        if window is not None and 'end' not in window:
            window.update(end=time.monotonic(), blurred=window['blurred'] and blurred and not self.lapsed(), found=found)

    def close(self, blurred):
        """The check of every page just before the videos end (after the last screenshot and the trace, before the
        contexts close): it covers what was recorded after the last step's check."""
        self.final = blurred and not self.lapsed()

    def confirmed_to_end(self):
        """Whether the blur is confirmed up to the end of the videos: the check at the end passed and no page
        reported a lapse after it (a lapse while the contexts closed belongs to no step)."""
        return self.final is True and len(self.lapses) == self.counted

    def document(self, flow_id, videos, log):
        """videos: {actor: file name in the journey folder}. log: the journey's step log, whose status is the result."""
        steps = []
        for entry in log:
            item = {'step': entry['step'], 'action': entry['action'], 'actor': entry['actor'], 'result': entry['status']}
            window = self.windows.get(entry['step'])
            if window is not None:
                end = window.get('end', window['start'])
                item.update(blurred=window['blurred'], sensitive_elements=window['found'],
                            video={actor: {'start_ms': max(0, round((window['start'] - self.opened[actor]) * 1000)),
                                           'end_ms': max(0, round((end - self.opened[actor]) * 1000))}
                                   for actor in videos if actor in self.opened})
            steps.append(item)
        return {'version': 1, 'flow': flow_id, 'videos': videos, 'note': TIMELINE_NOTE,
                'blur': {'selectors': self.selectors, 'style': BLUR_STYLE, 'screenshot_mask': True,
                         'lapses': len(self.lapses), 'final_check': self.confirmed_to_end()}, 'steps': steps}


# Playwright Test runs that ct.py run starts (docs/video.md): ct.py run writes this script next to the attempt's
# evidence and loads it into every Node process of the test with NODE_OPTIONS=--require. It does nothing until
# Playwright's own library (playwright-core) is loaded; then, through the hooks Playwright Test itself uses for its
# fixtures, every browser context the test opens records a video into CT_EVIDENCE_DIR/playwright-video/, gets the
# same blur script as the quick check before its first page, and when it closes, a timeline.json next to its videos
# places each browser action (page.goto, locator.fill, ...) in them. Action names only, never their arguments.
PLAYWRIGHT_HOOK = r'''"use strict";
// Clickthrough video hook (docs/video.md). Written by ct.py run for one attempt; loaded with NODE_OPTIONS=--require.
(() => {
  const evidence = process.env.CT_EVIDENCE_DIR;
  if (!evidence) return;
  const fs = require("fs");
  const path = require("path");
  const Module = require("module");
  const SPEC = __SPEC__;
  const STEP_TYPES = new Set(["Frame", "Page", "ElementHandle"]);
  const seen = new WeakSet();
  const load = Module._load;
  Module._load = function (request) {
    const result = load.apply(this, arguments);
    try {
      if (request === "playwright-core" && result && !seen.has(result) && result._instrumentation &&
          typeof result._instrumentation.addListener === "function") {
        seen.add(result);
        install(result._instrumentation);
      }
    } catch (error) {}
    return result;
  };

  function mine(zone) {
    return !!(zone && zone.frames && zone.frames[0] && zone.frames[0].file === __filename);
  }

  function install(instrumentation) {
    const open = new Set();
    instrumentation.addListener({
      runBeforeCreateBrowserContext: async (options) => {
        const base = path.join(evidence, "playwright-video");
        fs.mkdirSync(base, {recursive: true});
        const dir = fs.mkdtempSync(path.join(base, "context-"));
        options.recordVideo = Object.assign({}, options.recordVideo || {}, {dir});
      },
      runAfterCreateBrowserContext: async (context) => {
        const state = {context, pages: [], steps: [], lapses: 0, ready: 0, installed: false};
        open.add(state);
        try {
          await context.exposeBinding(SPEC.report, (source, message) => {
            if (message && (message.kind === "restored" || message.kind === "unblurred" || message.kind === "late")) state.lapses += 1;
            if (message && message.kind === "ready") state.ready += 1;
          });
          await context.addInitScript(SPEC.init);
          state.installed = true;
        } catch (error) {}
        const opened = (page) => {
          const video = page.video();
          const file = video ? video.path().catch(() => null) : Promise.resolve(null);
          state.pages.push({page, opened: Date.now(), file});
        };
        context.pages().forEach(opened);
        context.on("page", opened);
      },
      runBeforeCloseBrowserContext: async (context) => {
        const state = [...open].find((s) => s.context === context);
        if (!state) return;
        open.delete(state);
        let final = state.installed, found = 0;
        for (const entry of state.pages) {
          if (entry.page.isClosed()) continue;
          try {
            // A page that does not answer (a busy script) must not hold up the test's teardown: unconfirmed.
            let timer;
            const answer = await Promise.race([entry.page.evaluate(SPEC.check), new Promise((resolve, reject) => {
              timer = setTimeout(() => reject(new Error("no answer")), 5000);
            })]).finally(() => clearTimeout(timer));
            found += answer.found;
            if (answer.unblurred || answer.invalid.length || answer.restored) final = false;
          } catch (error) {
            final = false;
          }
        }
        try { await write(state, final, found); } catch (error) {}
      },
      onApiCallBegin: (zone, channel) => {
        if (!open.size || !channel || !STEP_TYPES.has(channel.type) || String(channel.method).startsWith("_") || mine(zone))
          return;
        const step = {action: String(zone.apiName || zone.title || channel.type + "." + channel.method),
                      start: Date.now(), end: null, result: "not finished"};
        zone.__clickthroughStep = step;
        for (const state of open) state.steps.push(step);
      },
      onApiCallEnd: (zone) => {
        const step = zone && zone.__clickthroughStep;
        if (!step) return;
        step.end = Date.now();
        step.result = zone.error ? "failed" : "done";
      },
    });
  }

  async function write(state, final, found) {
    const videos = {}, starts = {};
    let folder = null;
    for (const [index, entry] of state.pages.entries()) {
      const file = await entry.file;
      if (!file) continue;
      const actor = "page-" + (index + 1);
      folder = folder || path.dirname(file);
      if (path.dirname(file) !== folder) continue;
      videos[actor] = path.basename(file);
      starts[actor] = entry.opened;
    }
    if (!folder) return;
    const blurred = state.installed && state.ready > 0 && state.lapses === 0 && final;
    const steps = state.steps.map((step, index) => {
      const end = step.end === null ? Date.now() : step.end;
      const video = {};
      for (const [actor, opened] of Object.entries(starts)) {
        if (end < opened) continue;
        video[actor] = {start_ms: Math.max(0, step.start - opened), end_ms: Math.max(0, end - opened)};
      }
      return {step: index + 1, action: step.action, actor: "test", result: step.result, blurred, video};
    });
    const doc = {version: 1, flow: process.env.CT_FLOW_ID || null, runner: "playwright-test", videos, note: SPEC.note,
                 blur: {selectors: SPEC.selectors, style: SPEC.style, screenshot_mask: false, lapses: state.lapses,
                        final_check: final, sensitive_elements_at_end: found},
                 steps};
    fs.writeFileSync(path.join(folder, "timeline.json"), JSON.stringify(doc, null, 2));
  }
})();
'''
PLAYWRIGHT_NOTE = ('Written by the Clickthrough hook ct.py run loads into a Playwright test (docs/video.md). Each step is '
                   'one browser action the test made, in the order it began; offsets are milliseconds from the moment '
                   'each page (and its video) was opened, on the test\'s clock. While several contexts are open, each '
                   'action is placed in every one of them. "blurred" is true only when the blur script was added to '
                   'the context, reported from its pages, reported no lapse, and the check when the context closed '
                   'found every sensitive element blurred. The result of the run comes from the test and its exit '
                   'code; the video and this file are evidence of what the browser showed, never a result of their own.')


def playwright_hook(selectors):
    """The text of the hook ct.py run loads into a Playwright test run (PLAYWRIGHT_HOOK)."""
    spec = {'init': blur_init_script(selectors), 'check': f'({BLUR_SCRIPT})({json.dumps(blur_args(selectors, True))})',
            'selectors': list(selectors), 'style': BLUR_STYLE, 'report': BLUR_REPORT, 'note': PLAYWRIGHT_NOTE}
    return PLAYWRIGHT_HOOK.replace('__SPEC__', json.dumps(spec))


class Finding(Exception):
    """verify looked at a finished run and it does not hold: exit 1, unlike a command that could not run (2)."""


class NotChecked(AssertionError):
    """A step could not run, so nothing about the product was observed. Never a pass, and never a found defect."""


class Stopped(KeyboardInterrupt):
    """SIGTERM or SIGHUP, raised the way Ctrl-C raises KeyboardInterrupt. Left to their default, those signals end
    this process at once and the app, which runs in its own session, would outlive the run."""


def raise_stopped(signum, frame):
    raise Stopped(signal.Signals(signum).name)


def stop_on_signals():
    """Make SIGTERM and SIGHUP unwind like Ctrl-C, so the app's process group is stopped (and a sandbox container
    removed) on the way out. Returns the previous handlers for restore_signals."""
    import threading
    if threading.current_thread() is not threading.main_thread():
        return {}
    names = [name for name in ('SIGTERM', 'SIGHUP') if hasattr(signal, name)]
    return {name: signal.signal(getattr(signal, name), raise_stopped) for name in names}


def interrupted(exc):
    return f'stopped by {str(exc) or "SIGINT"} before the run finished; the app was stopped and the run is not a result'


def restore_signals(previous):
    for name, handler in previous.items():
        signal.signal(getattr(signal, name), handler)


def local_path(value):
    return isinstance(value, str) and value.startswith('/') and not value.startswith('//') and '\\' not in value \
        and len(value) <= 500 and not any(c.isspace() for c in value)


def parse_time(value):
    """ISO 8601 date-time with an explicit offset, such as 2026-03-01T09:00:00Z, as an aware datetime."""
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{3}|\.\d{6})?)?(Z|[+-]\d\d:\d\d)', value):
        raise ValueError('clock_install: time must be an ISO 8601 date-time with an offset, such as 2026-03-01T09:00:00Z')
    return datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)


def parse_duration(value):
    """Milliseconds from an integer number of milliseconds or a string such as 500ms, 45s, 30m, 2h or 3d."""
    if isinstance(value, int) and not isinstance(value, bool):
        ms = value
    elif isinstance(value, str) and re.fullmatch(r'(\d{1,9})(ms|s|m|h|d)', value):
        number, unit = re.fullmatch(r'(\d+)(ms|s|m|h|d)', value).groups()
        ms = int(number) * UNITS_MS[unit]
    else:
        ms = 0
    if not 1 <= ms <= MAX_ADVANCE_MS:
        raise ValueError('clock_advance: by must be a positive number of milliseconds or a duration such as 45s, 30m, 2h '
                         'or 3d, at most 400d')
    return ms


def validate_denied(step):
    if not local_path(step.get('path')):
        raise ValueError('denied: path must be a local absolute path on the configured app')
    method = step.get('method', 'GET')
    if method not in METHODS:
        raise ValueError(f'denied: method must be one of {", ".join(METHODS)}')
    status = step.get('status')
    if status is not None:
        # A redirect is not a refusal by itself: an app may redirect after a write it accepted.
        codes = status if isinstance(status, list) else [status]
        if not codes or len(codes) > 5 or not all(isinstance(c, int) and not isinstance(c, bool) and 400 <= c <= 599 for c in codes):
            raise ValueError('denied: status must be a 400-599 status code or a list of up to 5; '
                             'for a redirect use redirect_to')
    if 'redirect_to' in step and (not local_path(step['redirect_to']) or status is not None
                                  or step['redirect_to'] == step['path'] or re.search(r'[?#]', step['redirect_to'])):
        raise ValueError('denied: redirect_to must be a local path without a query (compared with the final URL path '
                         'for GET, the Location header otherwise), differ from path, and replaces status '
                         '(the final page after a redirect is usually 200)')
    if ('selector' in step) != ('value' in step) or ('selector' in step and (method != 'GET' or not isinstance(step['value'], str) or not step['value'])):
        raise ValueError('denied: selector and value (the denial message) go together and only apply to GET')
    if status is None and 'redirect_to' not in step and 'selector' not in step:
        raise ValueError('denied: say how the denial shows: status, redirect_to, or selector and value. '
                         'A missing element alone is not proof of a denial')
    if 'absent_text' in step and (not isinstance(step['absent_text'], str) or len(step['absent_text'].strip()) < 4):
        raise ValueError('denied: absent_text must be a string of at least 4 characters')
    if 'body' in step and (method == 'GET' or not isinstance(step['body'], dict)):
        raise ValueError('denied: body must be a JSON object and only applies to POST, PUT, PATCH or DELETE')


def validate_input_step(step):
    action = step['action']
    if not (isinstance(step.get('selector'), str) and step['selector'].strip()):
        raise ValueError(f'{action}: selector must be a nonempty string')
    if action == 'select':
        value = step.get('value')
        values = value if isinstance(value, list) else [value]
        if not values or len(values) > 20 or not all(isinstance(v, str) and len(v) <= 500 for v in values):
            raise ValueError('select: value must be an option value or label, or a list of up to 20 of them')
        return
    files = step.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_UPLOAD_FILES or not all(isinstance(f, dict) for f in files):
        raise ValueError(f'upload: files must be a list of 1 to {MAX_UPLOAD_FILES} objects')
    total = 0
    for file in files:
        if set(file) == {'path'}:
            path = file['path']
            if not isinstance(path, str) or not path or path.startswith(('/', '~')) or '\\' in path \
                    or '..' in Path(path).parts or len(path) > 500:
                raise ValueError('upload: path must be a project-relative file inside the project, listed in sandbox_files')
        elif set(file) == {'name', 'mime', 'bytes'}:
            name, size = file['name'], file['bytes']
            if not isinstance(name, str) or not name.strip() or len(name) > 200 or name in ('.', '..') \
                    or any(c in name for c in '/\\') or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ValueError('upload: name must be a file name of at most 200 characters without / or \\')
            if not isinstance(file['mime'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,63}/[A-Za-z0-9][A-Za-z0-9.+-]{0,63}', file['mime']):
                raise ValueError('upload: mime must be a media type such as image/png or text/csv')
            if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_UPLOAD_BYTES:
                raise ValueError(f'upload: bytes must be an integer from 0 to {MAX_UPLOAD_BYTES}')
            total += size
        else:
            raise ValueError('upload: each file is either {"path"} (a fixture in the project) or {"name", "mime", "bytes"} '
                             '(generated in memory)')
    if total > MAX_UPLOAD_BYTES:
        raise ValueError(f'upload: generated files in one step may total at most {MAX_UPLOAD_BYTES} bytes')


def upload_payload(step, root):
    """Arguments for set_input_files: generated files as in-memory buffers, fixtures as absolute paths that were
    checked to be regular files inside the project."""
    root = Path(root).resolve()
    payload = []
    for file in step['files']:
        if 'path' in file:
            target = (root / file['path']).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                raise NotChecked(f'upload: not checked: {file["path"]} is not a file inside the project')
            payload.append(str(target))
        else:
            size = file['bytes']
            data = (UPLOAD_PATTERN * (size // len(UPLOAD_PATTERN) + 1))[:size]
            payload.append({'name': file['name'], 'mimeType': file['mime'], 'buffer': data})
    if not all(isinstance(item, str) for item in payload) and not all(isinstance(item, dict) for item in payload):
        # Playwright takes paths or buffers in one call, not both: read the fixtures into memory.
        payload = [item if isinstance(item, dict) else
                   {'name': Path(item).name, 'mimeType': 'application/octet-stream', 'buffer': Path(item).read_bytes()}
                   for item in payload]
    return payload


def describe_upload(step):
    def one(file):
        if 'path' in file:
            return file['path']
        return f'{file.get("name")} ({file.get("bytes")} bytes, {file.get("mime")}, generated)'
    return f'Attach {", ".join(one(f) for f in step.get("files", []) if isinstance(f, dict))} to {step.get("selector", "")}'


def validate_step(step):
    action = step.get('action')
    if action not in ('goto', 'fill', 'click', 'reload', 'text', 'count', 'usable', *FAULT_FIELDS, *STEP_FIELDS):
        raise ValueError('unsupported step action')
    if action == 'goto' and (not step.get('path', '').startswith('/') or step['path'].startswith('//')):
        raise ValueError('goto needs a local absolute path')
    for field in ID_FIELDS:
        if field not in step:
            continue
        if action not in ASSERTIONS:
            raise ValueError(f'{action}: {field} only applies to assertion steps ({", ".join(ASSERTIONS)})')
        ids = step[field]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20 \
                or not all(isinstance(x, str) and x.strip() and len(x) <= 100 for x in ids):
            raise ValueError(f'{action}: {field} must be a list of 1 to 20 nonempty strings')
    if action in STEP_FIELDS:
        extra = set(step) - {'action', 'actor', *ID_FIELDS} - STEP_FIELDS[action]
        if extra:
            raise ValueError(f'{action}: unsupported fields {sorted(extra)}')
    if action == 'fill':
        if ('value' in step) == ('value_env' in step):
            raise ValueError('fill: needs exactly one of value (text in the configuration) or value_env (the name of an '
                             'environment variable that holds it, for credentials)')
        if 'value' in step and not isinstance(step['value'], str):
            raise ValueError('fill: value must be a string')
        if 'value_env' in step and not (isinstance(step['value_env'], str)
                                        and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', step['value_env'])):
            raise ValueError('fill: value_env must be the name of an environment variable, such as CT_TEST_PASSWORD')
    if action in ('select', 'upload'):
        validate_input_step(step)
    if action in ('focused', 'submit_twice') and not (isinstance(step.get('selector'), str) and step['selector'].strip()):
        raise ValueError(f'{action}: selector must be a nonempty string')
    if action == 'press':
        if not isinstance(step.get('key'), str) or not re.fullmatch(KEY, step['key']):
            raise ValueError('press: key must be a key name such as Tab, Shift+Tab, Enter, Space, Escape or ArrowDown '
                             '(use fill to enter text)')
        times = step.get('times', 1)
        if isinstance(times, bool) or not isinstance(times, int) or not 1 <= times <= MAX_PRESSES:
            raise ValueError(f'press: times must be an integer from 1 to {MAX_PRESSES}')
    if action == 'clear_cookies' and 'name' in step and not (
            isinstance(step['name'], str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', step['name'])):
        raise ValueError('clear_cookies: name must be one cookie name of letters, digits, _ . or -')
    if action in ('save_cookies', 'restore_cookies') and not (
            isinstance(step.get('label', COOKIE_LABEL), str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,19}', step.get('label', COOKIE_LABEL))):
        raise ValueError(f'{action}: label must be lowercase letters, digits, - or _, such as "signed-in"')
    if action == 'submit_twice' and 'expect_status' in step:
        code = step['expect_status']
        if isinstance(code, bool) or not isinstance(code, int) or not 400 <= code <= 599:
            raise ValueError('submit_twice: expect_status must be a 400-599 status code, such as 409 for a refused duplicate')
    if action == 'denied':
        validate_denied(step)
    elif action == 'clock_install' and 'time' in step:
        parse_time(step['time'])
    elif action == 'clock_advance':
        parse_duration(step.get('by'))
    if action not in FAULT_FIELDS:
        return
    extra = set(step) - {'action', *(('actor', *ID_FIELDS) if action == 'accessibility' else ())} - FAULT_FIELDS[action]
    if extra:
        raise ValueError(f'{action}: unsupported fields {sorted(extra)}')
    if action in REQUEST_FAULTS:
        pattern = step.get('path')
        if step.get('method') not in METHODS:
            raise ValueError(f'{action}: method must be one of {", ".join(METHODS)}')
        if not isinstance(pattern, str) or not re.fullmatch(r'/[A-Za-z0-9/_.~%*-]{0,199}', pattern) or pattern.startswith('//'):
            raise ValueError(f'{action}: path must be a path on the configured app, such as /items or /items/*')
    if action == 'error_response' and (isinstance(step.get('status'), bool) or step.get('status') not in ERROR_STATUSES):
        raise ValueError(f'error_response: status must be one of {", ".join(map(str, ERROR_STATUSES))}')
    if 'times' in step:
        times = step['times']
        if isinstance(times, bool) or not isinstance(times, int) or not 1 <= times <= MAX_FAULT_TIMES:
            raise ValueError(f'{action}: times must be an integer from 1 to {MAX_FAULT_TIMES}')
    if action == 'delay_request':
        ms = step.get('ms')
        if isinstance(ms, bool) or not isinstance(ms, int) or not 1 <= ms <= MAX_DELAY_MS:
            raise ValueError(f'delay_request: ms must be an integer from 1 to {MAX_DELAY_MS}')
    if 'expect_errors' in step:
        expected = step['expect_errors']
        if not isinstance(expected, list) or not expected or len(expected) > 5 or not all(isinstance(x, str) and len(x) >= 6 for x in expected):
            raise ValueError(f'{action}: expect_errors must be 1 to 5 strings of at least 6 characters')
    if action == 'accessibility' and step.get('impact', 'serious') not in IMPACTS:
        raise ValueError(f'accessibility: impact must be one of {", ".join(IMPACTS)}')


def validate_fault_order(steps):
    offline = faults = 0
    for step in steps:
        action = step['action']
        if action == 'offline':
            offline += 1
        elif action == 'online':
            if not offline:
                raise ValueError('online needs an earlier offline step')
            offline = 0
        elif action in REQUEST_FAULTS:
            faults += 1
        elif action == 'clear_faults':
            if not faults:
                raise ValueError('clear_faults needs an earlier request fault')
            faults = 0


def flow_actors(flow):
    return flow.get('actors') or [DEFAULT_ACTOR]


def step_actors(flow, step):
    """Actors a step acts as. Fault steps act on the only actor; together names its own."""
    if step.get('action') == 'together':
        return [s['actor'] for s in step['steps']]
    return [step.get('actor') or flow_actors(flow)[0]]


def validate_actors(flow):
    """Actors, together steps, clock order, timezone and server_time for one flow. Runs before any browser starts."""
    fid = flow.get('id')
    declared = 'actors' in flow
    names = flow.get('actors')
    if declared and (not isinstance(names, list) or not 1 <= len(names) <= MAX_ACTORS or len(set(names)) != len(names)
                     or not all(isinstance(n, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,19}', n) for n in names)):
        raise ValueError(f'{fid}: actors must be 1 to {MAX_ACTORS} unique lowercase names such as ["alice", "bob"]')
    names = flow_actors(flow)
    if 'timezone' in flow and (not isinstance(flow['timezone'], str)
                               or not re.fullmatch(r'UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+){1,2}', flow['timezone'])):
        raise ValueError(f'{fid}: timezone must be an IANA name such as UTC or Europe/Berlin')
    installed, navigated, clock_steps, saved = set(), set(), 0, set()
    for number, step in enumerate(flow['steps'], 1):
        action = step['action']
        where = f'{fid} step {number} ({action})'
        if 'actor' in step:
            if not declared:
                raise ValueError(f'{where}: actor needs a flow-level actors list')
            if action not in ACTOR_STEPS:
                raise ValueError(f'{where}: this step does not take an actor')
            if step['actor'] not in names:
                raise ValueError(f'{where}: unknown actor {step["actor"]!r}; declared actors are {names}')
        if action in FAULT_FIELDS and action != 'accessibility' and len(names) > 1:
            raise ValueError(f'{where}: network fault steps are only supported in single-actor flows')
        if action == 'together':
            subs = step.get('steps')
            if len(names) < 2 or not isinstance(subs, list) or not 2 <= len(subs) <= len(names):
                raise ValueError(f'{where}: needs a flow with at least two actors and 2 to {len(names)} steps')
            for sub in subs:
                if not isinstance(sub, dict) or set(sub) != {'action', 'actor', 'selector'} or sub['action'] != 'click' \
                        or not isinstance(sub['selector'], str) or not sub['selector'] or sub['actor'] not in names:
                    raise ValueError(f'{where}: each step must be exactly {{"actor", "action": "click", "selector"}} '
                                     'with a declared actor')
            if len({s['actor'] for s in subs}) != len(subs):
                raise ValueError(f'{where}: each actor may appear once')
            code = step.get('expect_status', 409)
            if isinstance(code, bool) or not isinstance(code, int) or not 400 <= code <= 599:
                raise ValueError(f'{where}: expect_status must be a 400-599 status code, such as 409 for a refused conflicting edit')
        for actor in step_actors(flow, step):
            if action == 'save_cookies':
                saved.add((actor, step.get('label', COOKIE_LABEL)))
            elif action == 'restore_cookies' and (actor, step.get('label', COOKIE_LABEL)) not in saved:
                raise ValueError(f'{where}: needs an earlier save_cookies by {actor} with the same label')
            if action == 'clock_install':
                clock_steps += 1
                if actor in installed:
                    raise ValueError(f'{where}: the clock is installed at most once per actor')
                if actor in navigated:
                    raise ValueError(f'{where}: install the clock before {actor} opens a page (Playwright installs it '
                                     'for the whole browser context and recommends doing so before navigating)')
                installed.add(actor)
            elif action == 'clock_advance':
                clock_steps += 1
                if actor not in installed:
                    raise ValueError(f'{where}: needs an earlier clock_install for {actor}')
            elif action == 'goto' or (action == 'denied' and step.get('method', 'GET') == 'GET'):
                navigated.add(actor)
    if 'server_time' in flow:
        note = flow['server_time']
        if not clock_steps or not isinstance(note, str) or not 10 <= len(note.strip()) <= 300:
            raise ValueError(f'{fid}: server_time must describe in 10 to 300 characters how the server clock or '
                             'server-side expiry was moved, and needs clock steps in the flow')


def validate_viewports(flow):
    fid = flow.get('id')
    if 'viewports' not in flow:
        return
    if 'viewport' in flow:
        raise ValueError(f'{fid}: use viewport (one size) or viewports (the journey once per size), not both')
    entries = flow['viewports']
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_VIEWPORTS or not all(isinstance(v, dict) for v in entries):
        raise ValueError(f'{fid}: viewports must be a list of 1 to {MAX_VIEWPORTS} objects')
    for entry in entries:
        size_ok = all(isinstance(entry.get(k), int) and not isinstance(entry.get(k), bool) and 200 <= entry[k] <= 4000
                      for k in ('width', 'height'))
        if set(entry) - {'name', 'width', 'height', 'mobile'} or not isinstance(entry.get('name'), str) \
                or not re.fullmatch(r'[a-z][a-z0-9_-]{0,19}', entry['name']) or not size_ok \
                or not isinstance(entry.get('mobile', False), bool):
            raise ValueError(f'{fid}: each viewport is {{"name", "width", "height"}} with a lowercase name, sizes from 200 '
                             'to 4000 and an optional "mobile": true')
    if len({v['name'] for v in entries}) != len(entries):
        raise ValueError(f'{fid}: viewport names must be unique')


def expand_viewports(flows):
    """One flow per declared viewport, with the ID JOURNEY@NAME; other flows are returned as they are. Each
    variant is a separate result with its own folder, evidence and step log."""
    out = []
    for flow in flows:
        if 'viewports' not in flow:
            out.append(flow)
            continue
        names = [v['name'] for v in flow['viewports']]
        for entry in flow['viewports']:
            variant = {k: v for k, v in flow.items() if k != 'viewports'}
            variant.update(id=f'{flow["id"]}@{entry["name"]}', journey=flow['id'], journey_viewports=names,
                           viewport={'width': entry['width'], 'height': entry['height']},
                           variant={'name': entry['name'], 'width': entry['width'], 'height': entry['height'],
                                    'mobile': bool(entry.get('mobile'))})
            out.append(variant)
    return out


def secret_names(config):
    """Environment variables the selected journeys, and the sessions they use, read with value_env."""
    used = {name for flow in config['flows'] for name in flow_sessions(flow).values()}
    steps = [s for flow in config['flows'] for s in flow['steps']]
    steps += [s for name, session in config.get('sessions', {}).items() if name in used for s in session['steps']]
    return sorted({s['value_env'] for s in steps if s.get('action') == 'fill' and 'value_env' in s})


def redact(value, secrets):
    """value with every secret string replaced, through lists and dicts. secrets: {env name: value}. Each
    value is also replaced where a request or a page carries it percent-encoded (a form sent with GET puts
    'Pa ss@w0rd!' in the address as 'Pa+ss%40w0rd%21', in either hex case; a browser's form encoding also turns
    '~' into %7E and keeps '*'), JSON-escaped or HTML-escaped. The longest text goes first, so a shorter one
    inside it cannot leave the rest of it in clear."""
    if isinstance(value, str):
        for name, secret in sorted(secrets.items(), key=lambda item: (-len(item[1] or ''), item[0])):
            if secret:
                value = _secret_form(secret).sub(lambda _, name=name: f'<value of {name}>', value)
        return value
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: redact(v, secrets) for k, v in value.items()}
    return value


def encoded_forms(value):
    """A regular expression that finds value as written and as a browser or an app passes it on: percent-encoded
    (either hex case; a space also as +), JSON-escaped and HTML-escaped."""
    chars = []
    for ch in value:
        forms = [re.escape(ch), '(?i:' + ''.join(f'%{b:02X}' for b in ch.encode('utf-8')) + ')']
        if ch == ' ':
            forms.append(r'\+')
        chars.append('(?:' + '|'.join(forms) + ')')
    escaped = {json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], html.escape(value),
               html.escape(value).replace('&#x27;', '&#39;'), html.escape(value, quote=False)} - {value}
    return '|'.join([''.join(chars)] + [re.escape(v) for v in sorted(escaped, key=len, reverse=True)])


@functools.lru_cache(maxsize=64)
def _secret_form(secret):
    return re.compile(encoded_forms(secret))


def flow_sessions(flow):
    """{actor: session name} for a flow's signed_in field (a name for a single-user flow, or an object per actor)."""
    chosen = flow.get('signed_in')
    if isinstance(chosen, str):
        return {flow_actors(flow)[0]: chosen}
    return dict(chosen or {})


def validate_sessions(data):
    """Top-level sessions (named sign-in steps) and each flow's signed_in reference. Runs before any browser starts."""
    sessions = data.get('sessions', {})
    if 'sessions' in data and (not isinstance(sessions, dict) or not 1 <= len(sessions) <= MAX_SESSIONS):
        raise ValueError(f'sessions must be an object of 1 to {MAX_SESSIONS} named sign-ins')
    for name, session in sessions.items():
        where = f'session {name}'
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,19}', name):
            raise ValueError(f'{where}: the name must be lowercase letters, digits, - or _, such as "admin"')
        steps = session.get('steps') if isinstance(session, dict) else None
        if not isinstance(steps, list) or not 1 <= len(steps) <= 30 or set(session) - {'steps', 'title'} \
                or not all(isinstance(x, dict) for x in steps):
            raise ValueError(f'{where}: needs steps (1 to 30 step objects) and at most a title')
        for step in steps:
            if step.get('action') not in SESSION_STEPS or 'actor' in step or set(step) & set(ID_FIELDS):
                raise ValueError(f'{where}: sign-in steps are {", ".join(SESSION_STEPS)}, without actor, case_ids or check_ids')
            validate_step(step)
        if not any(x['action'] in ASSERTIONS for x in steps):
            raise ValueError(f'{where}: needs an assertion that shows the sign-in worked, such as text on the signed-in page')
    for flow in data['flows']:
        if 'signed_in' not in flow:
            continue
        chosen, fid = flow['signed_in'], flow.get('id')
        if 'actors' in flow and not isinstance(chosen, dict) or 'actors' not in flow and not isinstance(chosen, str) \
                or not chosen:
            raise ValueError(f'{fid}: signed_in must be a session name, or with actors an object such as '
                             '{"alice": "admin"}')
        for actor, name in flow_sessions(flow).items():
            if actor not in flow_actors(flow):
                raise ValueError(f'{fid}: signed_in names an undeclared actor {actor!r}')
            if not isinstance(name, str) or name not in sessions:
                raise ValueError(f'{fid}: signed_in names an unknown session {name!r}; declared sessions are {sorted(sessions)}')


def read_config(path):
    data = json.loads(path.read_text())
    if data.get('version') != 1 or not data.get('flows'):
        raise ValueError('configuration needs version: 1 and nonempty flows')
    url = urlparse(data.get('base_url', ''))
    if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port:
        raise ValueError('base_url must be http://127.0.0.1:PORT')
    if not isinstance(data.get('start'), list) or not data['start'] or not all(isinstance(x, str) for x in data['start']):
        raise ValueError('start must be a nonempty command argument array')
    if len(data['flows']) > 100:
        raise ValueError('at most 100 flows per configured run')
    ids = set()
    for flow in data['flows']:
        fid = flow.get('id', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', fid) or fid in ids:
            raise ValueError('flow IDs must be unique safe filenames')
        if fid.lower() == 'data':
            raise ValueError('flow ID "data" is reserved: the run folder keeps the app\'s CT_DATA_DIR under data/; '
                             'choose another ID')
        ids.add(fid)
        if not flow.get('steps') or not any(s.get('action') in ASSERTIONS for s in flow['steps']):
            raise ValueError(f'{fid}: needs steps and an outcome assertion')
        if len(flow['steps']) > 100:
            raise ValueError('at most 100 steps per flow')
        for step in flow['steps']:
            if not isinstance(step, dict):
                raise ValueError(f'{fid}: every step must be an object')
            validate_step(step)
        validate_fault_order(flow['steps'])
        validate_actors(flow)
        validate_viewports(flow)
    validate_sessions(data)
    if data.get('isolation', 'run') not in ISOLATION:
        raise ValueError('isolation must be "run" (one app process for the whole run, the default) or "per_flow" '
                         '(a fresh app process and data folder for each journey)')
    declared = data.get('sandbox_files', [])
    if not isinstance(declared, list) or not all(isinstance(name, str) and name.strip() for name in declared):
        raise ValueError('sandbox_files must be a list of project-relative file paths, such as ["app.py"]')
    for flow in data['flows']:
        for step in flow['steps']:
            for file in step.get('files', []) if step.get('action') == 'upload' else []:
                # A fixture is part of the test: listing it binds its hash into the report and copies it into the sandbox.
                if 'path' in file and file['path'] not in declared:
                    raise ValueError(f'{flow["id"]}: upload fixture {file["path"]} must be listed in sandbox_files')
    return data


class Faults:
    """Bookkeeping for injected faults and for the errors they explain.

    An error is expected only when it can be traced to a fault that actually
    fired: the exact request a fault failed or dropped, requests that failed
    while the browser was offline, the browser's own "Failed to load resource"
    message for those requests, and messages that contain a string the test
    declared in expect_errors while that fault was active. A fault limited by
    times stops being active for expect_errors once a request it would have
    matched reaches the server: what happens after the app recovered is not
    explained by the fault. A request the browser cancelled because a goto,
    reload, back or forward step replaced the page that sent it is expected
    too, marked with that step, not with a fault. Everything else, including
    every HTTP error, stays an unexpected error.
    """

    def __init__(self):
        self.events = []
        self.faults = []
        self.step = 0
        self._requests = {}
        # Navigation bookkeeping per actor's page, in the order the page reported it: when each request was sent, each
        # navigation of the main frame (when it began, during which step, whether that step navigates the actor's page
        # itself, when its new document loaded), and when and on which page each request failed.
        self.action = None
        self.navigating = ()    # actors whose page the running step navigates itself (a NAVIGATIONS step)
        self._order = 0
        self._sent, self._navigations, self._failed = {}, {}, {}
        self._sent_step = {}    # id(request): (request, the step during which the browser sent it)
        self._result = None
        self.responses = None   # a list while a GET denial collects same-origin responses: [(actor, response)]

    def record(self, event, request=None, actor=None):
        """actor: for a failed request, the actor whose page reported it."""
        event['step'] = self.step
        self.events.append(event)
        if request is not None:
            self._requests[id(event)] = request
        if actor is not None:
            self._order += 1
            self._failed[id(event)] = (actor, self._order)

    def sent(self, request, actor, navigation=False, redirected_from=None):
        """A request the actor's page sent. navigation: a navigation request of the page's main frame, which begins a
        navigation unless it is a redirect of one already begun."""
        self._order += 1
        if not navigation:
            self._sent[request] = self._order
            return
        navigations = self._navigations.setdefault(actor, [])
        for nav in navigations:
            if redirected_from is not None and any(r is redirected_from for r in nav['requests']):
                nav['requests'].append(request)
                return
        by_step = actor in self.navigating
        navigations.append({'began': self._order, 'step': self.step, 'action': self.action,
                            'by_step': by_step, 'requests': [request], 'loaded': None})
        if by_step:
            # Only the step's own navigation is the first the page begins: one the new page then starts itself,
            # while the step still waits for it to load, is the page's, not the step's.
            self.navigating = tuple(a for a in self.navigating if a != actor)

    def loaded(self, actor):
        """A new document loaded in the actor's main frame (DOMContentLoaded; a same-document navigation such as
        pushState has none). It belongs to the navigation begun last: an earlier one that another navigation
        followed before any document loaded never loaded its own."""
        self._order += 1
        navigations = self._navigations.get(actor)
        if navigations and navigations[-1]['loaded'] is None:
            navigations[-1]['loaded'] = self._order

    def _cancelled_by(self, event):
        """The step whose navigation cancelled this failed request, or None. All of these must hold: the browser
        reported it cancelled (net::ERR_ABORTED); the request was sent before the main frame of its page began a
        navigation and failed after that; the navigation began while a goto, reload, back or forward step was
        navigating that actor's page; and it loaded a new document before any other navigation began. An abort
        with no such navigation in between, such as one the app made itself or one during a click, is not
        explained."""
        request = self._requests.get(id(event))
        if event.get('message') != CANCELLED or request is None or id(event) not in self._failed:
            return None
        sent = self._sent.get(request)
        actor, failed = self._failed[id(event)]
        for nav in self._navigations.get(actor, []):
            if sent is not None and sent < nav['began'] < failed and nav['by_step'] and nav['loaded'] is not None:
                return f'{nav["action"]} step {nav["step"]}'
        return None

    def sent_during(self, request):
        """Note the step during which the browser sent this request (the request is kept, so its id stays its own)."""
        self._sent_step.setdefault(id(request), (request, self.step))

    def sent_at(self, request):
        entry = self._sent_step.get(id(request))
        return entry[1] if entry and entry[0] is request else None

    def declare(self, step):
        fault = {'id': len(self.faults) + 1, 'action': step['action'], 'start': self.step, 'end': None, 'hits': 0,
                 'claimed': 0, 'spent_at': None, 'urls': [], 'requests': [], 'expect_errors': list(step.get('expect_errors', []))}
        fault.update({k: step[k] for k in ('method', 'path', 'ms', 'status', 'times') if k in step})
        self.faults.append(fault)
        self.events.append({'kind': 'fault', 'step': self.step, 'id': fault['id'], 'fault': fault['action'],
                            **{k: fault[k] for k in ('method', 'path', 'ms', 'status', 'times', 'expect_errors') if fault.get(k)}})
        return fault

    def claim(self, method, path):
        """The fault for this request, counted against its times limit at once: a request that arrives while an
        earlier one is still being handled must not also get a fault that was declared to fire once."""
        fault = self.match(method, path)
        if fault:
            fault['claimed'] += 1
            return fault
        for spent in self.faults:
            # times used up (and every faulted request handled), and this request goes to the real server: messages
            # from here on are not the fault's doing.
            if spent['spent_at'] is None and spent['end'] is None and spent['action'] in REQUEST_FAULTS \
                    and spent['method'] == method and fnmatch.fnmatchcase(path, spent['path']) \
                    and spent['claimed'] >= spent.get('times', float('inf')) and spent['hits'] >= spent['claimed']:
                spent['spent_at'] = len(self.events)
        return None

    def lift(self, action):
        kinds = ('offline',) if action == 'online' else REQUEST_FAULTS
        ids = []
        for fault in self.faults:
            if fault['end'] is None and fault['action'] in kinds:
                fault['end'] = self.step
                ids.append(fault['id'])
        self.events.append({'kind': 'fault_cleared', 'step': self.step, 'ids': ids})

    def match(self, method, path):
        for fault in self.faults:
            if fault['end'] is None and fault['action'] in REQUEST_FAULTS and fault['method'] == method \
                    and fnmatch.fnmatchcase(path, fault['path']) and fault['claimed'] < fault.get('times', float('inf')):
                return fault

    def hit(self, fault, url, request=None, **extra):
        fault['hits'] += 1
        fault['urls'].append(url)
        if request is not None:
            fault['requests'].append(request)
        self.events.append({'kind': 'fault_hit', 'step': self.step, 'id': fault['id'], 'fault': fault['action'],
                            'method': fault.get('method'), 'url': url, **extra})

    @staticmethod
    def _active(fault, step):
        return fault['start'] <= step and (fault['end'] is None or step < fault['end'])

    def resolve(self):
        """Tag expected errors; return (unexpected errors, request faults that never fired)."""
        if self._result:
            return self._result
        errors = [e for e in self.events if e['kind'] in ERROR_KINDS]
        for event in (e for e in errors if e['kind'] == 'network'):
            request = self._requests.get(id(event))
            for fault in self.faults:
                caused = request is not None and any(r is request for r in fault['requests'])
                if not caused and fault['action'] == 'offline' and self._active(fault, event['step']) \
                        and 'ERR_INTERNET_DISCONNECTED' in str(event.get('message')):
                    fault['hits'] += 1
                    fault['urls'].append(event['url'])
                    caused = True
                if caused:
                    event['expected_by'] = fault['id']
                    break
            cancelled = None if 'expected_by' in event else self._cancelled_by(event)
            if cancelled:
                event['expected_by'] = cancelled
        # The response an error_response fault itself fulfilled, by request identity. Any other HTTP error, such as
        # a real 500 from the server while the fault is active, stays unexpected.
        for event in (e for e in errors if e['kind'] == 'http'):
            request = self._requests.get(id(event))
            for fault in self.faults:
                if fault['action'] == 'error_response' and request is not None \
                        and any(r is request for r in fault['requests']) and event.get('status') == fault['status']:
                    event['expected_by'] = fault['id']
                    break
        for position, event in enumerate(self.events):
            if event['kind'] not in ('console', 'pageerror'):
                continue
            message = str(event.get('message'))
            candidates = [f for f in self.faults if f['hits'] and self._active(f, event['step'])
                          and (f['spent_at'] is None or position < f['spent_at'])]
            if message.startswith('Failed to load resource') and ('net::ERR_' in message or 'a status of ' in message):
                for fault in candidates:
                    injected = fault['action'] == 'error_response'
                    if injected != ('net::ERR_' not in message) or (injected and f'a status of {fault["status"]}' not in message):
                        continue     # a network-failure message is never explained by an injected status, or the reverse
                    if event.get('url') in fault['urls']:
                        fault['urls'].remove(event['url'])  # one browser message per failed request
                        event['expected_by'] = fault['id']
                        break
                continue
            for fault in candidates:
                if any(text in message for text in fault['expect_errors']):
                    event['expected_by'] = fault['id']
                    break
        unexpected = [e for e in errors if 'expected_by' not in e]
        unused = [f for f in self.faults if f['action'] in REQUEST_FAULTS and not f['hits']]
        self._result = (unexpected, unused)
        return self._result

    def warnings(self):
        """Offline windows in which no request failed. The flow still passes, but the app was never seen
        trying the network while offline, so the offline scenario may not have been exercised."""
        return [f'offline from step {f["from_step"]} to {f["until_step"] or "the end"}: {f["warning"]}'
                for f in self.summary() if 'warning' in f]

    def summary(self):
        self.resolve()   # offline hits are counted here
        quiet = 'no request was made (or failed) while the browser was offline, so the offline scenario was not exercised'
        return [{'id': f['id'], 'action': f['action'], 'from_step': f['start'], 'until_step': f['end'], 'hits': f['hits'],
                 **{k: f[k] for k in ('method', 'path', 'ms', 'status', 'times') if k in f},
                 **({'warning': quiet} if f['action'] == 'offline' and not f['hits'] else {})} for f in self.faults]


class Clocks:
    """Per-actor browser clock bookkeeping, and the "browser clock only" flag.

    Moving the browser clock does not move the server's. Once an actor's clock has been advanced, any request
    that actor's browser then sends to the app is answered by a server that still runs on real time. An assertion
    made by that actor after such a request may depend on server-enforced time (a session expiry, a server-rendered
    date), so it is flagged "browser clock only" unless the flow declares, in server_time, how server time was moved.
    The flag is a warning on the result, not a failure, and it never turns into a pass by itself.
    """

    def __init__(self, server_time=None):
        self.server_time = server_time
        self.actors = {}
        self.flags = []

    def install(self, actor, step, time_text=None):
        self.actors[actor] = {'actor': actor, 'installed_at_step': step, 'time': time_text or 'current time',
                              'advanced_ms': 0, 'advanced_at_step': None, 'request_after_advance': None}

    def advance(self, actor, step, ms):
        state = self.actors[actor]
        state['advanced_ms'] += ms
        state['advanced_at_step'] = state['advanced_at_step'] or step

    def request(self, actor, step):
        state = self.actors.get(actor)
        if state and state['advanced_at_step'] and state['request_after_advance'] is None:
            state['request_after_advance'] = step

    def assertion(self, actor, step):
        """Return the flag for an assertion by actor at step, or None."""
        state = self.actors.get(actor)
        if not state or state['request_after_advance'] is None or self.server_time:
            return None
        flag = {'step': step, 'actor': actor, 'flag': BROWSER_CLOCK_ONLY,
                'message': f'step {step} ({actor}): {BROWSER_CLOCK_ONLY}. The browser clock was moved forward '
                           f'{state["advanced_ms"]} ms and the app was contacted at step {state["request_after_advance"]}, '
                           'but the server clock was not moved, so a server-enforced outcome (such as session expiry) '
                           'was not tested. Declare server_time if the server side was moved another way.'}
        self.flags.append(flag)
        return flag

    def warnings(self):
        return [f['message'] for f in self.flags]

    def summary(self):
        out = {'note': CLOCK_NOTE, 'actors': list(self.actors.values()), 'flags': self.flags}
        if self.server_time:
            out['server_time_declared'] = self.server_time
            out['server_time_note'] = 'Declared by the journey; Clickthrough recorded it and did not verify it.'
        return out


HAR_VERSION = '1.2'
# A body larger than this is stored cut, with a comment saying so; binary bodies are not stored, only their size.
MAX_STORED_BODY = 1024 * 1024
TEXT_TYPES = re.compile(r'^text/|json|javascript|ecmascript|xml|x-www-form-urlencoded|graphql|csv|svg', re.I)
CAPTURE_NOTE = ('Network traffic of each step is a HAR 1.2 file (step-N.har: requests the page sent while the step ran, '
                'with headers, cookies and text bodies) and its console messages and page exceptions are step-N.console.json. '
                'Both are private evidence like the trace: they hold whatever the app sent, including session cookies. '
                'Values read with value_env are replaced before they are written. ct.py export redacts them further and '
                'cuts bodies by report size before anything is shared.')


def iso_time(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def cookie_list(value, response=False):
    """HAR cookies from a Cookie header (name=value; name=value) or one Set-Cookie header (name=value; attributes)."""
    cookies = []
    for part in ([value.split(';', 1)[0]] if response else value.split(';')):
        name, sep, val = part.strip().partition('=')
        if sep and name:
            cookies.append({'name': name, 'value': val})
    return cookies


class Capture:
    """Per-journey network (HAR 1.2) and console capture, and the journey's timeline.

    Requests are attributed to the step during which the page sent them; console messages and page exceptions to the
    step during which they were reported. Nothing here can fail a journey: a request whose details cannot be read is
    still an entry, with _error saying why."""

    def __init__(self, flow, multi):
        self.flow, self.multi = flow, multi
        self.step = 1
        self.started = time.time()
        self.sent = {}              # id(request): (request, step, actor, wall time)
        self.entries = []           # (step, entry)
        self.console = []
        self.timeline = []
        self.done = set()

    # -- timeline
    def mark(self, kind, step=None, **fields):
        now = time.time()
        self.timeline.append({'kind': kind, 'at': iso_time(now), 't_ms': round((now - self.started) * 1000),
                              **({'step': step} if step else {}), **fields})

    # -- browser events
    def attach(self, page, actor):
        tag = {'_actor': actor} if self.multi else {}
        page.on('request', lambda request: self.sent.setdefault(id(request), (request, self.step, tag, time.time())))
        page.on('requestfinished', lambda request: self.finish(request, None))
        return tag

    def console_message(self, msg, tag):
        try:
            location = msg.location or {}
            self.console.append({'step': self.step, **({'actor': tag['_actor']} if tag else {}), 'time': iso_time(time.time()),
                                 'type': str(msg.type), 'text': str(msg.text), 'url': str(location.get('url', '')),
                                 'line': location.get('lineNumber')})
        except Exception as exc:    # never let capture fail the journey
            self.console.append({'step': self.step, 'type': 'unreadable', 'text': f'console message not readable: {exc}'})

    def page_error(self, err, tag):
        self.console.append({'step': self.step, **({'actor': tag['_actor']} if tag else {}), 'time': iso_time(time.time()),
                             'type': 'exception', 'text': str(err), 'stack': str(getattr(err, 'stack', '') or '')})

    def finish(self, request, failure):
        sent = self.sent.get(id(request))
        if sent is None or sent[0] is not request or id(request) in self.done:
            return
        self.done.add(id(request))
        _, step, tag, wall = sent
        try:
            entry = self.entry(request, wall, failure)
        except Exception as exc:
            entry = self.bare(request, wall, f'details could not be read: {exc}')
        entry.update(pageref=f'step-{step}', **tag)
        self.entries.append((step, entry))

    @staticmethod
    def bare(request, wall, error):
        url = str(getattr(request, 'url', ''))
        return {'startedDateTime': iso_time(wall), 'time': 0,
                'request': {'method': str(getattr(request, 'method', 'GET')), 'url': url, 'httpVersion': 'unknown',
                            'cookies': [], 'headers': [], 'queryString': [], 'headersSize': -1, 'bodySize': -1},
                'response': {'status': 0, 'statusText': '', 'httpVersion': 'unknown', 'cookies': [], 'headers': [],
                             'content': {'size': 0, 'mimeType': ''}, 'redirectURL': '', 'headersSize': -1, 'bodySize': -1},
                'cache': {}, 'timings': {'send': 0, 'wait': 0, 'receive': 0}, '_error': error}

    @staticmethod
    def body_fields(data, mime):
        """(text fields for a HAR body, size). Binary or oversized bodies are described, not stored whole."""
        if data is None:
            return {}, 0
        size = len(data)
        if not TEXT_TYPES.search(mime or 'text/plain'):
            return {'comment': 'binary body not stored'}, size
        cut = size > MAX_STORED_BODY
        fields = {'text': data[:MAX_STORED_BODY].decode('utf-8', 'replace')}
        if cut:
            fields['comment'] = f'stored cut to {MAX_STORED_BODY} bytes of {size}'
        return fields, size

    def entry(self, request, wall, failure):
        from urllib.parse import parse_qsl
        headers = [{'name': h['name'], 'value': h['value']} for h in request.headers_array()]
        lower = {h['name'].lower(): h['value'] for h in headers}
        url = request.url
        query = [{'name': k, 'value': v} for k, v in parse_qsl(urlparse(url).query, keep_blank_values=True)]
        har_request = {'method': request.method, 'url': url, 'httpVersion': 'unknown',
                       'cookies': cookie_list(lower.get('cookie', '')), 'headers': headers, 'queryString': query,
                       'headersSize': -1, 'bodySize': 0}
        post = request.post_data_buffer
        if post is not None:
            mime = lower.get('content-type', '')
            text, size = self.body_fields(post, mime)
            har_request['postData'] = {'mimeType': mime, **text, 'params': []}
            if 'x-www-form-urlencoded' in mime and 'text' in text:
                har_request['postData']['params'] = [{'name': k, 'value': v} for k, v in parse_qsl(text['text'], keep_blank_values=True)]
            har_request['bodySize'] = size
        timing = request.timing or {}
        start = timing.get('startTime')
        started = start / 1000 if isinstance(start, (int, float)) and start > 0 else wall

        def span(a, b):
            first, last = timing.get(a, -1), timing.get(b, -1)
            return round(last - first, 3) if first is not None and last is not None and first >= 0 and last >= first else -1
        timings = {'blocked': -1, 'dns': span('domainLookupStart', 'domainLookupEnd'),
                   'connect': span('connectStart', 'connectEnd'), 'ssl': span('secureConnectionStart', 'connectEnd'),
                   'send': 0, 'wait': max(0, span('requestStart', 'responseStart')),
                   'receive': max(0, span('responseStart', 'responseEnd'))}
        try:
            response = request.response()     # a request that failed after its answer began (aborted body) still has one
        except Exception:
            response = None
        entry = {'startedDateTime': iso_time(started), 'time': round(sum(v for v in timings.values() if v > 0), 3),
                 'request': har_request, 'cache': {}, 'timings': timings, '_resourceType': str(request.resource_type)}
        if failure:
            entry['_error'] = str(failure)
        if response is None:
            entry['response'] = self.bare(request, wall, '')['response']
            entry['_error'] = str(failure or 'no response')
            return entry
        response_headers = [{'name': h['name'], 'value': h['value']} for h in response.headers_array()]
        mime = next((h['value'] for h in response_headers if h['name'].lower() == 'content-type'), '')
        try:
            text, size = self.body_fields(response.body(), mime)
        except Exception as exc:     # a redirect, or a body the browser no longer holds
            text, size = {'comment': f'body not available: {" ".join(str(exc).split())[:200]}'}, -1
        entry['response'] = {
            'status': response.status, 'statusText': str(response.status_text or ''), 'httpVersion': 'unknown',
            'cookies': [c for h in response_headers if h['name'].lower() == 'set-cookie'
                        for line in h['value'].split('\n') for c in cookie_list(line, response=True)],
            'headers': response_headers, 'content': {'size': max(size, 0), 'mimeType': mime, **text},
            'redirectURL': next((h['value'] for h in response_headers if h['name'].lower() == 'location'), ''),
            'headersSize': -1, 'bodySize': size}
        return entry

    def failed(self, request):
        self.finish(request, getattr(request, 'failure', None) or 'failed')

    # -- files
    def write(self, folder, steps, description, secrets, browser_version=None):
        """Write step-N.har and step-N.console.json for each step that ran (1..steps); return the per-step index.
        A request still open when the journey ended is an entry with _error, so every sent request is counted."""
        for request, step, tag, wall in list(self.sent.values()):
            if id(request) not in self.done:
                self.done.add(id(request))
                entry = self.bare(request, wall, 'no response before the journey ended')
                entry.update(pageref=f'step-{step}', **tag)
                self.entries.append((step, entry))
        index = []
        for number in range(1, steps + 1):
            entries = sorted((e for s, e in self.entries if s == number), key=lambda e: e['startedDateTime'])
            page_start = next((m['at'] for m in self.timeline if m['kind'] == 'step_start' and m.get('step') == number),
                              iso_time(self.started))
            har = {'log': {'version': HAR_VERSION,
                           'creator': {'name': 'Clickthrough', 'version': '2.1', 'comment': 'ct.py check'},
                           **({'browser': {'name': 'chromium', 'version': browser_version}} if browser_version else {}),
                           'pages': [{'startedDateTime': page_start, 'id': f'step-{number}',
                                      'title': f'{self.flow["id"]} step {number}: {description(number)}',
                                      'pageTimings': {'onContentLoad': -1, 'onLoad': -1}}],
                           'entries': entries}}
            messages = [m for m in self.console if m['step'] == number]
            (folder / f'step-{number}.har').write_text(json.dumps(redact(har, secrets), indent=1))
            (folder / f'step-{number}.console.json').write_text(json.dumps(redact(messages, secrets), indent=1))
            index.append({'step': number, 'har': f'step-{number}.har', 'entries': len(entries),
                          'failed_requests': sum(1 for e in entries if e.get('_error') or e['response']['status'] >= 400),
                          'console': f'step-{number}.console.json', 'messages': len(messages),
                          'errors': sum(1 for m in messages if m['type'] in ('error', 'exception'))})
        return index


def release_together(prepared, now=time.perf_counter):
    """Release prepared actions back to back in the listed order. prepared: [(actor, selector, release_callable)].

    Returns the release record. Each release is a single call into one actor's page, so the gap between the first and
    the last is the driver's round-trip time; RACE_NOTE says what that does and does not show.
    """
    start = now()
    released = []
    for actor, selector, release in prepared:
        release()
        released.append({'actor': actor, 'selector': selector, 'at_ms': round((now() - start) * 1000, 3)})
    return {'order': [r['actor'] for r in released], 'released': released,
            'spread_ms': released[-1]['at_ms'] if released else 0, 'note': RACE_NOTE}


def judge_denial(step, status, path, content):
    """Raise AssertionError unless the response really was a denial. status: final response status (None if no
    response was seen); path: final URL path for GET, the path a write was redirected to (its Location header) for
    other methods; content: response body or page HTML.

    For a write (POST, PUT, PATCH, DELETE) only a 4xx/5xx status, or a 3xx to the declared redirect_to, counts:
    a redirect alone is what many apps answer after a write they ACCEPTED."""
    method = step.get('method', 'GET')
    if status is None:
        raise NotChecked(f'denied: not checked: no response was received for {method} {step["path"]}')
    if 'status' in step:
        codes = step['status'] if isinstance(step['status'], list) else [step['status']]
        if status not in codes or status < 400:
            raise AssertionError(f'denied: {method} {step["path"]} answered {status}, expected {" or ".join(map(str, codes))}')
    if 'redirect_to' in step:
        redirected = status < 400 if method == 'GET' else 300 <= status < 400
        if path != step['redirect_to'] or not redirected:
            raise AssertionError(f'denied: {method} {step["path"]} ended at {path} with {status}, '
                                 f'expected a redirect to {step["redirect_to"]}')
    # With only selector and value, the declared denial message is the signal; the caller asserts it on the page.
    if step.get('absent_text') and step['absent_text'] in (content or ''):
        raise AssertionError(f'denied: {step["absent_text"]!r} appears in the response to {method} {step["path"]}: '
                             'the protected content was exposed')


def checkable(response):
    """A response whose body is text the protected content could appear in (or of unknown type)."""
    kind = ((getattr(response, 'headers', None) or {}).get('content-type') or '').lower()
    return not kind or kind.startswith('text/') or any(t in kind for t in ('json', 'xml', 'javascript'))


def check_denial_bodies(step, index, actor, context, page, response, calls, faults, clocks):
    """absent_text must not appear in any raw response of a GET denial: the document as sent (before scripts ran),
    each redirect hop, every fetch/XHR the page made during the step, and the rendered page. The body of a redirect
    hop is not available from the browser, so that URL is requested once more with the actor's cookies and without
    following redirects. A body that cannot be read leaves the denial not checked."""
    bodies, unread, refetched, truncated = [], [], [], []
    if response is not None:
        hops, request = [], response.request.redirected_from
        while request is not None:
            hops.append(request)
            request = request.redirected_from
        for request in reversed(hops):
            hop = request.response()
            try:
                data = hop.body()
            except Exception:
                clocks.request(actor, index)
                try:
                    data = context.request.fetch(request.url, method='GET', max_redirects=0, fail_on_status_code=False).body()
                    refetched.append(request.url)
                except Exception:
                    unread.append(request.url)
                    continue
            bodies.append(('redirect hop', request.url, data))
        sources = [('page as sent', response)] + [('response fetched by the page', c) for c in calls if checkable(c)]
        for label, item in sources:
            try:
                bodies.append((label, item.url, item.body()))
            except Exception:
                unread.append(item.url)
    checked = []
    for label, url, data in bodies:
        checked.append(url)
        if len(data) > MAX_DENIAL_BODY:
            truncated.append(url)
        if step['absent_text'] in data[:MAX_DENIAL_BODY].decode('utf-8', 'replace'):
            faults.events.append({'kind': 'denial_bodies_checked', 'step': index, 'actor': actor, 'urls': checked})
            raise AssertionError(f'denied: {step["absent_text"]!r} appears in the {label} {url}: the protected content '
                                 'was exposed')
    rendered = page.content() if response is not None else ''
    checked.append('rendered page')
    event = {'kind': 'denial_bodies_checked', 'step': index, 'actor': actor, 'urls': checked}
    event.update({k: v for k, v in (('refetched', refetched), ('truncated', truncated), ('unread', unread)) if v})
    faults.events.append(event)
    if step['absent_text'] in rendered:
        raise AssertionError(f'denied: {step["absent_text"]!r} appears in the rendered page after {step["path"]}: '
                             'the protected content was exposed')
    if unread:
        raise NotChecked(f'denied: not checked: the response body of {unread[0]} could not be read, so '
                         f'{step["absent_text"]!r} may have been sent')


def redirect_path(origin, response):
    """Path a non-GET denial request was redirected to (it is sent with max_redirects=0), or its own path.
    A Location on another origin never matches a declared redirect_to."""
    location = (getattr(response, 'headers', None) or {}).get('location')
    if not (300 <= response.status < 400 and location):
        return urlparse(response.url).path
    target = urljoin(response.url, location)
    same = urlparse(target)[:2] == urlparse(origin)[:2]
    return urlparse(target).path if same else target


def write_denial_warnings(flow):
    """A denied write passes on the status alone, which cannot show the data was left unchanged. Warn for each
    denied POST/PUT/PATCH/DELETE with no later text or count check (by another actor, in a multi-user flow).
    Returns {step number: warning}."""
    warnings = {}
    steps = flow.get('steps') or []
    for number, step in enumerate(steps, 1):
        if step.get('action') != 'denied' or step.get('method', 'GET') == 'GET':
            continue
        actor = step_actors(flow, step)[0]
        later = [s for s in steps[number:] if s.get('action') in ('text', 'count')
                 and ('actors' not in flow or step_actors(flow, s)[0] != actor)]
        if not later:
            warnings[number] = (f'step {number}: denied {step["method"]} {step["path"]} has no later text or count check '
                                + ('by another actor ' if 'actors' in flow else '')
                                + 'that the data is unchanged; a refusal status does not prove the write was not applied')
    for number, step in enumerate(steps, 1):
        if step.get('action') == 'submit_twice' and not any(s.get('action') in ('text', 'count') for s in steps[number:]):
            warnings[number] = (f'step {number}: submit_twice on {step["selector"]} has no later text or count check, so '
                                'nothing shows whether the second submit was applied')
    return warnings


def expect_status_events(events, step, status, limit=1, later=False, label=None, url=None):
    """Mark HTTP errors with an expected status, and the browser's console message for each, as expected.

    At most limit of each are marked, in order. Only events of that step count. With later=True (submit_twice,
    together) the answer may arrive while a later step runs, so the HTTP error counts by the request it answers:
    only a request the browser sent during that step (sent_at_step), never one a later step sent. A console
    message then counts only for one of those marked errors (the same URL, when the message has one), arriving at
    that step or after. With url, only an HTTP error for that URL is marked. Everything else stays unexpected.
    """
    label = label or f'step {step}'
    counts = {'http': 0, 'console': 0}
    console = f'Failed to load resource: the server responded with a status of {status}'
    if later:
        marked = []
        for event in events:
            if 'expected_by' not in event and event['kind'] == 'http' and event.get('sent_at_step') == step \
                    and event.get('step', 0) >= step and event.get('status') == status and counts['http'] < limit \
                    and url in (None, event.get('url')):
                event['expected_by'] = label
                counts['http'] += 1
                marked.append(event.get('url'))
        for event in events:
            if 'expected_by' not in event and event['kind'] == 'console' and event.get('step', 0) >= step \
                    and str(event.get('message', '')).startswith(console) and counts['console'] < counts['http'] \
                    and (not event.get('url') or event['url'] in marked):
                if event.get('url'):
                    marked.remove(event['url'])
                event['expected_by'] = label
                counts['console'] += 1
        return counts['http']
    for event in events:
        if 'expected_by' in event or event.get('step') != step:
            continue
        kind = event['kind']
        if kind == 'http' and event.get('status') == status and counts['http'] < limit and url in (None, event.get('url')):
            event['expected_by'] = label
            counts['http'] += 1
        elif kind == 'console' and str(event.get('message', '')).startswith(console) and counts['console'] < limit:
            event['expected_by'] = label
            counts['console'] += 1
    return counts['http']


def step_log(flow, done, failed_at=None, flags=(), warnings=None, failed_as='failed'):
    """One entry per configured step, labelled with the actor(s) who performed it. warnings: {step number: text}.
    failed_as: the status of the step at failed_at, 'failed' or 'not checked' (the step could not run)."""
    flagged = {f['step']: f['flag'] for f in flags}
    warnings = warnings or {}
    log = []
    for number, step in enumerate(flow['steps'], 1):
        status = 'done' if number <= done else (failed_as if number == failed_at else 'not run')
        entry = {'step': number, 'actor': ', '.join(step_actors(flow, step)), 'action': step['action'],
                 'description': describe_step(step), 'status': status}
        if number in flagged:
            entry['flag'] = flagged[number]
        if number in warnings:
            entry['warning'] = warnings[number]
        log.append(entry)
    return log


def load_axe():
    source = (Path(__file__).resolve().parent / 'vendor' / 'axe.min.js').read_bytes()
    if hashlib.sha256(source).hexdigest() != AXE_SHA256:
        raise ValueError('vendored axe-core does not match the pinned hash')
    return source.decode()


def failing_violations(violations, impact):
    floor = IMPACTS.index(impact)
    # A violation with no recognised impact is treated as failing, never as a pass.
    return [v for v in violations if v.get('impact') not in IMPACTS or IMPACTS.index(v['impact']) >= floor]


def axe_artifact(raw, impact, url):
    node = lambda n: {'target': n.get('target'), 'html': str(n.get('html', ''))[:300], 'failure': n.get('failureSummary')}
    brief = lambda v: {'id': v.get('id'), 'impact': v.get('impact'), 'help': v.get('help'), 'helpUrl': v.get('helpUrl'),
                       'nodes': [node(n) for n in v.get('nodes', [])[:20]], 'node_count': len(v.get('nodes', []))}
    return {'tool': 'axe-core', 'version': AXE_VERSION, 'page_url': url, 'impact_threshold': impact, 'note': AXE_NOTE,
            'violations': [brief(v) for v in raw.get('violations', [])],
            'needs_review': [{'id': v.get('id'), 'impact': v.get('impact'), 'help': v.get('help'), 'node_count': len(v.get('nodes', []))}
                             for v in raw.get('incomplete', [])]}


def axe_script(source):
    """A page function that always installs the vendored axe-core and runs that copy, never one the page
    already has (a bundled axe, or an element with id="axe"). Evaluated, unlike a script tag, it is not
    blocked by the page's CSP."""
    return ('async (pinned) => {\nconst before = window.axe;\n' + source + '\n;const mine = window.axe;\n'
            'if (!mine || mine === before || typeof mine.run !== "function" || mine.version !== pinned) {\n'
            '  return {error: "the vendored axe-core " + pinned + " could not be installed on this page; window.axe is "'
            ' + (mine && mine.version ? "axe-core " + mine.version + " from the page" : typeof mine)};\n}\n'
            'const r = await mine.run(document, {resultTypes: ["violations", "incomplete"]});\n'
            'return {version: mine.version, violations: r.violations, incomplete: r.incomplete,\n'
            '        frames: document.querySelectorAll("iframe, frame").length};\n}')


def run_axe(page, source, folder, index, impact, results, secrets=None):
    """secrets: {env name: value} typed with value_env; the page address can hold one (a form sent with GET),
    so it is recorded with them replaced, in the artifact, the result and the frame warning."""
    raw = page.evaluate(axe_script(source), AXE_VERSION)
    if raw.get('error') or raw.get('version') != AXE_VERSION:
        raise NotChecked('accessibility: not checked: ' + str(raw.get('error') or 'axe-core reported a different version'))
    url = redact(page.url, secrets or {})
    artifact = axe_artifact(raw, impact, url)
    failing = failing_violations(artifact['violations'], impact)
    name = f'step-{index}-axe.json'
    (folder / name).write_text(json.dumps(artifact, indent=2))
    frames = raw.get('frames')
    results.append({'step': index, 'artifact': name, 'impact_threshold': impact, 'axe_version': AXE_VERSION,
                    'violations': len(artifact['violations']), 'failing': len(failing),
                    'needs_review': len(artifact['needs_review']), 'page_url': url,
                    'frames_not_checked': frames if isinstance(frames, int) and not isinstance(frames, bool) else None})
    if failing:
        found = ', '.join(f'{v["id"]} ({v["impact"]})' for v in failing)
        raise AssertionError(f'accessibility: {len(failing)} violation(s) at or above {impact}: {found}; see {name}')


def frame_warning(entry):
    """Warning for an accessibility result whose page had frames (axe ran in the top document only), or None."""
    frames = entry.get('frames_not_checked')
    if frames:
        return (f'step {entry["step"]}: accessibility checked the top document of {entry.get("page_url")} only; '
                f'{frames} frame(s) on it were not checked')


def axe_line(entry):
    """One report line for an accessibility result: what was found, and what was not decided or not checked."""
    text = f'{entry["violations"]} violation(s), {entry["failing"]} at or above {entry["impact_threshold"]}'
    if 'needs_review' in entry:
        text += f', {entry["needs_review"]} need review by a person'
    if entry.get('frames_not_checked') is not None:
        text += f', {entry["frames_not_checked"]} frame(s) not checked'
    return text + (f', on {entry["page_url"]}' if entry.get('page_url') else '')


STOP_SECONDS = 3


def poll_held(process):
    """process.poll() with SIGINT, SIGTERM and SIGHUP held. CPython's Popen.poll takes its waitpid lock just before
    the try/finally that releases it, so a stop raised at that instant leaves the lock held: the app would never be
    reaped and the final process.wait() in stop() would never return. Held here, the stop is raised after the poll."""
    held = [getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGHUP') if hasattr(signal, name)]
    if not hasattr(signal, 'pthread_sigmask'):
        return process.poll()
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, held)
    try:
        return process.poll()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def group_alive(process):
    """Whether any process is left in the app's process group (the start command leads its own session). The
    leader is reaped first, so an exited leader does not count as a member."""
    poll_held(process)
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop(process, seconds=STOP_SECONDS):
    """Stop the app's whole process group, not only the command that leads it: a wrapper such as npm or sh can exit
    on SIGTERM while the server it started is still shutting down, or ignores SIGTERM, and still holds the port.
    SIGTERM first, then SIGKILL for whatever is left after seconds, each time waiting until the group is empty."""
    if process is None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not group_alive(process):
            return
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + seconds
        while group_alive(process):
            if time.monotonic() >= deadline:
                break
            time.sleep(.05)
        else:
            return
    process.wait()


def compare(current, previous):
    old = {f['id']: f['status'] for f in previous.get('flows', [])}
    changes = [{'id': f['id'], 'before': old.get(f['id'], 'not_run'), 'after': f['status']} for f in current['flows']]
    changes += [{'id': fid, 'before': status, 'after': 'removed'} for fid, status in old.items() if fid not in {f['id'] for f in current['flows']}]
    return changes


def describe_denied(step):
    signals = []
    if 'status' in step:
        codes = step['status'] if isinstance(step['status'], list) else [step['status']]
        signals.append('status ' + ' or '.join(map(str, codes)))
    if 'redirect_to' in step:
        signals.append(f'a redirect to {step["redirect_to"]}')
    if 'selector' in step:
        signals.append(f'{step["selector"]} showing “{step["value"]}”')
    text = f'Confirm {step.get("method", "GET")} {step.get("path", "")} is denied: ' + ', '.join(signals)
    return text + (f'; “{step["absent_text"]}” must not appear' if step.get('absent_text') else '')


def describe_step(step):
    action = step.get('action')
    selector = step.get('selector', '')
    value = step.get('value', '')
    target = f'{step.get("method", "")} {step.get("path", "")}'
    if action == 'denied':
        return describe_denied(step)
    if action == 'together':
        clicks = ', then '.join(f'{s.get("actor")} clicks {s.get("selector")}' for s in step.get('steps', []))
        return f'Release together ({clicks}). Best-effort ordering, not a guaranteed race'
    if action == 'clock_install':
        return f'Install a controllable browser clock at {step.get("time", "the current time")} ({BROWSER_CLOCK_ONLY})'
    if action == 'clock_advance':
        by = step.get('by')
        return f'Move the browser clock forward {f"{by} ms" if isinstance(by, int) else by} ({BROWSER_CLOCK_ONLY}; the server clock is not moved)'
    limit = f' (first {step["times"]} matching request{"s" if step["times"] != 1 else ""} only)' if step.get('times') else ''
    if action == 'error_response':
        return f'Fault: answer {target} with status {step.get("status", "")} without contacting the server' + limit
    if action in REQUEST_FAULTS:
        return {'fail_request': f'Fault: fail {target} before it reaches the server',
                'drop_response': f'Fault: let {target} reach the server, then drop the response',
                'delay_request': f'Fault: delay {target} by {step.get("ms", "")} ms'}[action] + limit
    return {'offline': 'Fault: take the browser offline', 'online': 'Fault cleared: bring the browser back online',
            'clear_faults': 'Fault cleared: remove all request faults',
            'accessibility': f'Run axe-core on the current page; fail on {step.get("impact", "serious")} or worse. Covers only part of accessibility',
            'press': f'Press {step.get("key", "")}' + (f' {step["times"]} times' if step.get('times', 1) != 1 else ''),
            'focused': f'Confirm keyboard focus is on {selector}',
            'submit_twice': f'Submit twice: two clicks on {selector}, back to back'
                            + (f'; one refusal with status {step["expect_status"]} is expected' if 'expect_status' in step else ''),
            'fits': 'Confirm the page is no wider than the viewport (no sideways scrolling)',
            'select': f'Choose {"; ".join(f"“{v}”" for v in (value if isinstance(value, list) else [value]))} in {selector}',
            'upload': describe_upload(step),
            'back': 'Go back one page in the browser history', 'forward': 'Go forward one page in the browser history',
            'clear_cookies': ('Remove the browser cookie ' + step['name'] if step.get('name') else 'Remove all browser cookies')
                             + ' (the server-side session is unchanged)',
            'save_cookies': f'Remember the browser cookies as “{step.get("label", COOKIE_LABEL)}” (in memory only)',
            'restore_cookies': f'Put back the cookies remembered as “{step.get("label", COOKIE_LABEL)}”',
            'goto': f'Open {step.get("path", "")}', 'reload': 'Reload the page',
            'fill': (f'Enter <value of {step["value_env"]}> into {selector}' if 'value_env' in step
                     else f'Enter “{value}” into {selector}'),
            'click': f'Click {selector}',
            'text': f'Confirm {selector} displays “{value}”',
            'count': f'Confirm {value} matching elements for {selector}',
            'usable': f'Confirm {selector} is visible and unobstructed'}.get(action, str(step))


def status_label(status):
    return 'not checked' if status == 'not_checked' else status


def run_status(flows):
    """fail if any flow failed, else not_checked if any flow could not be checked, else pass."""
    statuses = {f['status'] for f in flows}
    return 'fail' if 'fail' in statuses else ('not_checked' if 'not_checked' in statuses else 'pass')


NOTES_FILE = 'notes.jsonl'
MAX_NOTES = 500


def read_notes(folder):
    """The notes added to a result folder with `ct.py note` (notes.jsonl, one JSON object a line). Lines that are not a
    note are skipped; a symlinked file is not read."""
    path = Path(folder) / NOTES_FILE
    if path.is_symlink() or not path.is_file():
        return []
    notes = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            note = json.loads(line)
        except ValueError:
            continue
        if isinstance(note, dict) and isinstance(note.get('text'), str) and isinstance(note.get('at'), str):
            notes.append({k: note[k] for k in ('at', 'author', 'text', 'flow', 'step') if k in note})
    return notes[-MAX_NOTES:]


def note_applies(note, flow_id):
    """A note for this journey: named by its ID, or by the journey's ID for one viewport result of it."""
    target = note.get('flow')
    return isinstance(target, str) and (target == flow_id or str(flow_id).startswith(target + '@'))


def merge_timeline(timeline, notes, flow_id):
    """The journey's markers with its notes in place: a note for a step right after that step's last marker, any
    other note at its time (after the end when it was added later)."""
    markers = [m for m in timeline or [] if isinstance(m, dict)]
    keyed = [((i, 0), m) for i, m in enumerate(markers)]
    for note in notes:
        if not note_applies(note, flow_id):
            continue
        item = dict(note, kind='note')
        steps = [i for i, m in enumerate(markers) if m.get('step') == note.get('step')] if note.get('step') else []
        position = steps[-1] + .5 if steps else sum(1 for m in markers if str(m.get('at', '')) <= note['at']) - .5
        keyed.append(((position, 1), item))
    return [m for _, m in sorted(keyed, key=lambda pair: (pair[0], str(pair[1].get('at', ''))))]


def describe_marker(marker):
    """One line for a timeline marker or note."""
    kind, step = marker.get('kind'), marker.get('step')
    where = f'step {step}' if step else ''
    if kind == 'note':
        return f'Note by {marker.get("author") or "someone"}' + (f' on {where}' if where else '') + f': {marker.get("text", "")}'
    if kind == 'step_start':
        return f'Step {step} started' + (f' [{marker["actor"]}]' if marker.get('actor') else '') + f': {marker.get("label", "")}'
    if kind == 'step_end':
        return f'Step {step} {marker.get("status", "ended")}'
    if kind == 'failure':
        return f'Failure ({marker.get("status", "fail")})' + (f' at {where}' if where else '') + f': {marker.get("label", "")}'
    return str(marker.get('label') or kind)


def capture_line(entry):
    """Requests and console messages of one step, for a report."""
    text = f'{entry.get("entries", 0)} request(s)'
    if entry.get('failed_requests'):
        text += f' ({entry["failed_requests"]} failed or 4xx/5xx)'
    text += f', {entry.get("messages", 0)} console message(s)'
    if entry.get('errors'):
        text += f' ({entry["errors"]} error(s) or exception(s))'
    return text


def save_report(out, report, summary=True):
    """Write summary.json (unless summary is False) and report.html, with the notes in out/notes.jsonl."""
    if summary:
        (out / 'summary.json').write_text(json.dumps(report, indent=2))
    esc = lambda x: html.escape(str(x))
    cards = []
    notes_all = read_notes(out)
    for flow in report.get('sessions', []) + report['flows']:
        evidence = ''.join(f'<a href="{esc(p)}">{esc("Recording" if p.endswith(".webm") else Path(p).name)}</a> ' for p in flow.get('artifacts', {}))
        screenshots = [p for p in flow.get('artifacts', {}) if p.endswith('.png')]
        preview = next((p for p in screenshots if Path(p).name.startswith('failure')), max(screenshots, key=lambda p: int(re.search(r'step-(\d+)', p).group(1)) if re.search(r'step-(\d+)', p) else 0) if screenshots else None)
        visual = f'<details><summary>View captured screen</summary><img style="max-width:100%" alt="Captured flow result" src="{esc(preview)}"></details>' if preview else ''
        if flow.get('step_log'):
            label = (lambda e: f'[{e["actor"]}] ') if flow.get('actors') else (lambda e: '')
            captured = {c.get('step'): c for c in flow.get('captures', []) if isinstance(c, dict)}
            steps = ''.join(f'<li>{esc(label(e) + e["description"])} · {esc(e["status"])}'
                            + (f' · <strong>{esc(e["flag"])}</strong>' if e.get('flag') else '')
                            + (' · not in the trace' if e.get('trace') else '')
                            + (f' · <a href="{esc(flow["id"] + "/" + captured[e["step"]]["har"])}">{esc(capture_line(captured[e["step"]]))}</a>'
                               if e.get('step') in captured else '') + '</li>' for e in flow['step_log'])
        else:
            steps = ''.join(f'<li>{esc(describe_step(s))}</li>' for s in flow.get('steps', []))
        actors = f'<p>Actors, each in its own browser context (separate cookies and storage): {esc(", ".join(flow["actors"]))}. Evidence files are named after the actor.</p>' if flow.get('actors') else ''
        together = ''.join(f'<li>Step {r["step"]}: released in order {esc(" → ".join(r["order"]))} within {r["spread_ms"]} ms</li>' for r in flow.get('together', []))
        together = f'<p>Together steps. {esc(RACE_NOTE)}</p><ul>{together}</ul>' if together else ''
        clock = flow.get('clock')
        clock = (f'<p>Clock. {esc(CLOCK_NOTE)}' + (f' Server time, as declared by the journey and not verified: {esc(clock["server_time_declared"])}' if clock.get('server_time_declared') else '') + '</p>') if clock else ''
        faults = ''.join(f'<li>{esc(describe_step(f))} (steps {f["from_step"]}–{esc(f["until_step"] or "end")}; triggered {f["hits"]}×)</li>' for f in flow.get('faults', []))
        faults = f'<p>Injected faults, each recorded in events.json. Errors they caused are marked expected there, as are requests a goto, reload, back or forward step cancelled; all other errors still fail the flow.</p><ul>{faults}</ul>' if faults else ''
        axe = ''.join(f'<li>Step {a["step"]}: {esc(axe_line(a))} (axe-core {esc(a["axe_version"])}; <a href="{esc(a["artifact"])}">details</a>)</li>' for a in flow.get('accessibility', []))
        axe = f'<p>Accessibility checks. {esc(AXE_NOTE)}</p><ul>{axe}</ul>' if axe else ''
        notes = ''.join(f'<p>{esc(n)}</p>' for n in flow.get('notes', []))
        if flow.get('name'):     # a sign-in, shown before the journeys that reuse it
            notes += f'<p>{esc(flow.get("note", ""))} Used by: {esc(", ".join(flow.get("used_by", [])))}.</p>'
        if flow.get('viewport'):
            v = flow['viewport']
            notes += (f'<p>Viewport {esc(v["name"])}: {v["width"]}×{v["height"]}'
                      + (', mobile emulation (touch input, mobile viewport rules)' if v.get('mobile') else '')
                      + f'. One of {len(flow.get("journey_viewports", []))} runs of journey {esc(flow.get("journey"))}.</p>')
        if flow.get('signed_in'):
            who = ', '.join(f'{a} as session {n}' for a, n in flow['signed_in'].items())
            notes += f'<p>Signed-in session reused, not signed in again in this journey: {esc(who)}.</p>'
        warnings = ''.join(f'<li>{esc(w)}</li>' for w in flow.get('warnings', []))
        warnings = f'<p><strong>Warnings</strong></p><ul>{warnings}</ul>' if warnings else ''
        timeline = merge_timeline(flow.get('timeline'), notes_all, flow['id'])
        timeline = ''.join(f'<li class="{esc(m.get("kind"))}"><time>+{esc(m.get("t_ms", ""))} ms</time> {esc(describe_marker(m))}</li>'
                           if m.get('kind') != 'note' else f'<li class="note"><strong>{esc(describe_marker(m))}</strong> <time>{esc(m["at"])}</time></li>'
                           for m in timeline)
        timeline = f'<details open><summary>Timeline</summary><ol class="timeline">{timeline}</ol></details>' if timeline else ''
        cards.append(f'<article><h2>{esc(flow["id"])} · {esc(flow["title"])} — {esc(status_label(flow["status"]))}</h2><p>{esc(flow.get("error", "All configured assertions passed."))}</p>{warnings}{actors}{notes}{clock}<ol>{steps}</ol>{timeline}{together}{faults}{axe}<p>{evidence}</p>{visual}</article>')
    changes = ''.join(f'<li>{esc(c["id"])}: {esc(c["before"])} → {esc(c["after"])}</li>' for c in report.get('changes', []))
    flows_seen = [f['id'] for f in report.get('sessions', []) + report['flows']]
    run_notes = [n for n in notes_all if not any(note_applies(n, fid) for fid in flows_seen)]
    if run_notes:
        cards.append('<article><h2>Notes on this run</h2><ul>' + ''.join(
            f'<li><strong>{esc(describe_marker(dict(n, kind="note")))}</strong>' + (f' (journey {esc(n["flow"])})' if n.get('flow') else '')
            + f' <time>{esc(n["at"])}</time></li>' for n in run_notes) + '</ul></article>')
    if report.get('capture'):
        cards.insert(0, f'<p>{esc(report["capture"].get("note", CAPTURE_NOTE))}</p>')
    (out / 'report.html').write_text('''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Clickthrough evidence</title><style>body{font:16px system-ui;max-width:960px;margin:40px auto;padding:0 20px;color:#172535;background:#f4f6fa}article{background:white;border:1px solid #ccd5e0;border-radius:12px;padding:20px;margin:20px 0}h1{font-size:36px}a{color:#145cc2}li{margin:8px 0}code{overflow-wrap:anywhere}</style>'''
        + f'<h1>Clickthrough · {esc(status_label(report["status"]))}</h1><p>Configured browser checks only. This is not a whole-product readiness verdict.</p><p>Mode: {esc(report["mode"])}</p>' + (f'<p>Runner {esc(report["runner_sha256"][:12])}' + (f', image {esc(report.get("image"))} ({esc(str(report["image_id"])[:19])})' if report.get('image_id') else '') + '</p>' if report.get('runner_sha256') else '') + (f'<p>App isolation: {esc(report["isolation"])}. {esc(ISOLATION_NOTE.get(report["isolation"], ""))}</p>' if report.get('isolation') else '') + f'<p>{esc(report.get("error", ""))}</p><p>Private evidence: traces and recordings may contain sensitive data. Review before sharing.</p><p>{len(report["flows"])} journeys checked · {sum(f["status"] == "pass" for f in report["flows"])} passed</p><h2>Changes since previous run</h2><ul>{changes or "<li>No previous run supplied.</li>"}</ul>' + ''.join(cards) + '</html>')


def open_actor(browser, flow, folder, name, faults, clocks, origin, state=None, selectors=SENSITIVE_DEFAULTS,
               on_report=None, recorder=None):
    """A fresh browser context for one actor: own cookies, storage, clock, trace and video. The same origin rule
    applies to every actor's context. selectors: the sensitive elements blurred in every document the context opens.
    on_report(actor, message): called with what the blur script in its pages reports (a lapse of the blur)."""
    options = {'viewport': flow.get('viewport', {'width': 1280, 'height': 800}), 'record_video_dir': str(folder),
               'service_workers': 'block'}
    if 'timezone' in flow:
        options['timezone_id'] = flow['timezone']
    if flow.get('variant', {}).get('mobile'):
        options.update(is_mobile=True, has_touch=True)
    if state is not None:
        options['storage_state'] = state     # a signed-in session, copied in memory; the context is still its own
    context = browser.new_context(**options)
    context.set_default_timeout(4000)
    # Before the page exists, so the video never shows a document without the blur. The report function first, so
    # the blur script in every document can say when the blur lapsed.
    if on_report is not None:
        context.expose_binding(BLUR_REPORT, lambda source, message: on_report(name, message))
    context.add_init_script(blur_init_script(selectors))
    tag = {'actor': name} if 'actors' in flow else {}
    holder = {}

    def route_request(route):
        # Browser routing is defense in depth, not host network isolation.
        request = route.request
        faults.sent_during(request)
        if not request.url.startswith(origin + '/'):
            return route.abort()
        clocks.request(name, faults.step)
        fault = faults.claim(request.method, urlparse(request.url).path)
        if not fault:
            return route.continue_()
        try:
            if fault['action'] == 'error_response':
                # Answered here; the request never reaches the server.
                faults.hit(fault, request.url, request, status=fault['status'])
                return route.fulfill(status=fault['status'], content_type='text/plain; charset=utf-8',
                                     body=f'Injected by Clickthrough: HTTP {fault["status"]}')
            if fault['action'] == 'delay_request':
                faults.hit(fault, request.url)
                try:
                    deadline = time.monotonic() + fault['ms'] / 1000
                    while not request.failure and time.monotonic() < deadline:
                        holder['page'].wait_for_timeout(min(100, max(1, (deadline - time.monotonic()) * 1000)))
                    if request.failure:
                        # The page gave up on it while it was held (its own timeout aborted it): it never reaches the
                        # server, so only then is the request traced to the fault. A request sent on that later fails
                        # at the server is not caused by the delay and stays an unexpected error. The route is still
                        # settled, so Playwright is not left waiting on it when the journey ends.
                        fault['requests'].append(request)
                        return route.abort('aborted')
                    return route.continue_()
                except Exception:
                    if request.failure or holder['page'].is_closed():
                        return      # abandoned by the page, or the journey ended while it was held: nothing to send on
                    raise
            if fault['action'] == 'drop_response':
                # The request really reaches the server; the browser never sees the answer.
                status = route.fetch().status
                faults.hit(fault, request.url, request, upstream_status=status)
            else:
                faults.hit(fault, request.url, request)
            route.abort('failed')
        except Exception as exc:
            faults.record({'kind': 'network', 'url': request.url, 'message': f'fault injection failed: {exc}'})
            route.abort('failed')
    context.route('**/*', route_request)
    context.tracing.start(screenshots=True, snapshots=True, sources=False)
    page = holder['page'] = context.new_page()
    recorder = recorder or Capture(flow, False)
    har_tag = recorder.attach(page, name)

    def on_page_error(err):
        recorder.page_error(err, har_tag)
        faults.record({'kind': 'pageerror', 'message': str(err), **tag})

    def on_console(msg):
        recorder.console_message(msg, har_tag)
        if msg.type == 'error':
            faults.record({'kind': 'console', 'message': msg.text, 'url': msg.location.get('url', ''), **tag})

    def on_request(req):
        try:
            main = req.is_navigation_request() and req.frame is page.main_frame
        except Exception:   # a request with no frame (from a service worker) does not navigate the page
            main = False
        faults.sent(req, name, main, req.redirected_from if main else None)

    def on_request_failed(req):
        recorder.failed(req)
        faults.record({'kind': 'network', 'url': req.url, 'message': req.failure, **tag}, req, name)
    page.on('pageerror', on_page_error)
    page.on('console', on_console)
    page.on('request', on_request)
    page.on('domcontentloaded', lambda _: faults.loaded(name))
    page.on('requestfailed', on_request_failed)

    def on_response(res):
        if res.status >= 400:
            request = getattr(res, 'request', None)
            sent = faults.sent_at(request) if request is not None else None
            faults.record({'kind': 'http', 'url': res.url, 'status': res.status, **tag,
                           **({'sent_at_step': sent} if sent is not None else {})}, request)
        if faults.responses is not None and res.url.startswith(origin + '/'):
            faults.responses.append((name, res))
    page.on('response', on_response)
    return context, page


def run_step(step, index, flow, actors, origin, expect, faults, clocks, folder, axe_source, result, expected, memory):
    """memory: state that lives only for this journey and is never written anywhere, such as saved cookies."""
    action = step['action']
    if action == 'together':
        prepared = []
        for sub in step['steps']:
            locator = actors[sub['actor']][1].locator(sub['selector'])
            locator.click(trial=True)   # every control must be actionable before anything is released
            handle = locator.element_handle()
            if handle is None:
                raise NotChecked(f'together: not checked: {sub["selector"]} for {sub["actor"]} could not be prepared')
            prepared.append((sub['actor'], sub['selector'], lambda h=handle: h.evaluate('el => el.click()')))
        record = dict(release_together(prepared), step=index)
        result.setdefault('together', []).append(record)
        faults.events.append({'kind': 'together', 'step': index, 'order': record['order'], 'released': record['released']})
        if 'expect_status' in step:
            # At least one prepared action must be allowed to win, so at most n - 1 refusals are expected.
            expected.append((index, step['expect_status'], len(prepared) - 1, True, f'together step {index}'))
        return
    actor = step_actors(flow, step)[0]
    context, page = actors[actor]
    locator = page.locator(step['selector']) if 'selector' in step and action != 'denied' else None
    if action == 'goto': page.goto(origin + step['path'])
    elif action == 'reload': page.reload()
    elif action == 'fill' and 'value_env' in step:
        name = step['value_env']
        if name not in os.environ:
            raise NotChecked(f'fill: not checked: the environment variable {name} is not set')
        memory['secrets'][name] = os.environ[name]
        if actor not in memory['trace_cut']:
            # A trace stores the typed value (checked against Playwright 1.58), so it ends before the first secret.
            context.tracing.stop_chunk(path=str(memory['trace_path'](actor)))
            memory['trace_cut'][actor] = index
            result.setdefault('trace_gaps', []).append({'actor': actor, 'from_step': index, 'reason': f'value_env {name}'})
            faults.events.append({'kind': 'trace_stopped', 'step': index, 'actor': actor, 'reason': f'value_env {name}'})
            if SECRET_NOTE not in result.setdefault('notes', []):
                result['notes'].append(SECRET_NOTE)
        locator.fill(os.environ[name])
    elif action == 'fill': locator.fill(step['value'])
    elif action == 'click': locator.click()
    elif action == 'text': expect(locator).to_have_text(step['value'])
    elif action == 'count': expect(locator).to_have_count(step['value'])
    elif action == 'usable':
        expect(locator).to_be_visible()
        locator.click(trial=True)  # Checks occlusion and actionability without activation.
    elif action == 'fits':
        try:
            size = page.evaluate(FITS_SCRIPT)
            content, viewport = int(size['content']), int(size['viewport'])
        except Exception as exc:
            raise NotChecked(f'fits: not checked: the page width could not be read: {exc}')
        faults.events.append({'kind': 'fits', 'step': index, 'actor': actor, 'content_width': content, 'viewport_width': viewport})
        if content > viewport:
            raise AssertionError(f'fits: the page is {content}px wide but the viewport is {viewport}px wide, so it scrolls '
                                 'sideways')
    elif action == 'select':
        locator.select_option(step['value'])
    elif action == 'upload':
        locator.set_input_files(upload_payload(step, memory['root']))
    elif action in ('back', 'forward'):
        before = page.url
        response = page.go_back() if action == 'back' else page.go_forward()
        # A new tab starts on about:blank, so going back from the first page "succeeds" and leaves the app.
        if response is None and (page.url == before or not page.url.startswith(origin + '/')):
            raise NotChecked(f'{action}: not checked: there is no page of the app to go {action} to in this actor\'s history')
    elif action in ('clear_cookies', 'save_cookies', 'restore_cookies'):
        label = step.get('label', COOKIE_LABEL)
        event = {'kind': 'cookies', 'step': index, 'actor': actor, 'action': action}
        if action == 'clear_cookies':
            event['removed'] = step.get('name', 'all')
            context.clear_cookies(**({'name': step['name']} if 'name' in step else {}))
        elif action == 'save_cookies':
            memory[(actor, label)] = context.cookies()
            event.update(label=label, count=len(memory[(actor, label)]))
        else:
            context.clear_cookies()
            context.add_cookies(memory[(actor, label)])
            event.update(label=label, count=len(memory[(actor, label)]))
        faults.events.append(event)     # names and counts only, never a cookie value
        if COOKIE_NOTE not in result.setdefault('notes', []):
            result['notes'].append(COOKIE_NOTE)
    elif action == 'press':
        for _ in range(step.get('times', 1)):
            page.keyboard.press(step['key'])
        faults.events.append({'kind': 'keys', 'step': index, 'actor': actor, 'key': step['key'], 'times': step.get('times', 1)})
    elif action == 'focused':
        expect(locator).to_be_focused()
    elif action == 'submit_twice':
        locator.dblclick()     # real input: if the first click disables or replaces the control, the second does nothing
        faults.events.append({'kind': 'submit_twice', 'step': index, 'actor': actor, 'selector': step['selector'], 'clicks': 2})
        result.setdefault('notes', [])
        if SUBMIT_NOTE not in result['notes']:
            result['notes'].append(SUBMIT_NOTE)
        if 'expect_status' in step:
            # The first submit must be allowed to win, so at most one refusal is expected.
            expected.append((index, step['expect_status'], 1, True, f'submit_twice step {index}'))
    elif action == 'offline':
        faults.declare(step)
        context.set_offline(True)
    elif action == 'online':
        context.set_offline(False)
        faults.lift(action)
    elif action in REQUEST_FAULTS:
        faults.declare(step)
    elif action == 'clear_faults':
        faults.lift(action)
    elif action == 'accessibility':
        run_axe(page, axe_source, folder, index, step.get('impact', 'serious'), result['accessibility'], memory['secrets'])
    elif action == 'clock_install':
        clock = getattr(context, 'clock', None)
        if clock is None:
            raise NotChecked('clock_install: not checked: this Playwright has no clock API (added in 1.45)')
        if 'time' in step:
            clock.install(time=parse_time(step['time']))
        else:
            clock.install()
        clocks.install(actor, index, step.get('time'))
    elif action == 'clock_advance':
        ms = parse_duration(step['by'])
        clocks.advance(actor, index, ms)   # first, so requests fired by due timers during the jump are counted
        context.clock.fast_forward(ms)
    elif action == 'denied':
        method = step.get('method', 'GET')
        if method == 'GET':
            faults.responses = []
            try:
                response = page.goto(origin + step['path'])
                status = response.status if response else None
                if status and status >= 400:
                    expected.append((index, status, 1, False, f'denied step {index}'))
                judge_denial(step, status, urlparse(page.url).path, page.content() if response else '')
                if 'selector' in step:
                    expect(page.locator(step['selector'])).to_have_text(step['value'])
                if step.get('absent_text'):
                    try:
                        page.wait_for_load_state('networkidle')   # let the page finish asking its API
                    except Exception:
                        pass   # a page that keeps polling never goes idle; the responses seen so far are checked
                calls = [r for a, r in faults.responses if a == actor and r.request.resource_type in ('fetch', 'xhr')]
            finally:
                faults.responses = None
            for call in calls:
                if call.status in API_DENIAL_STATUSES:
                    expected.append((index, call.status, 1, False, f'denied step {index}', call.url))
            if step.get('absent_text'):
                check_denial_bodies(step, index, actor, context, page, response, calls, faults, clocks)
        else:
            # Sent with this actor's cookies; not routed, so it is built only from the configured origin and
            # never follows a redirect.
            clocks.request(actor, index)
            response = context.request.fetch(origin + step['path'], method=method, data=step.get('body'),
                                             max_redirects=0, fail_on_status_code=False)
            faults.events.append({'kind': 'denial_request', 'step': index, 'actor': actor, 'method': method,
                                  'url': origin + step['path'], 'status': response.status})
            judge_denial(step, response.status, redirect_path(origin, response), response.text())
    if action in ASSERTIONS:
        clocks.assertion(actor, index)


SETUP_FAILED = 'not checked: the journey could not be set up, so none of its steps ran'


def run_flow(browser, expect, flow, origin, out, report, axe_source, states=None, results=None, capture=None, root=None,
             selectors=None):
    """Run one journey. states: {session name: storage state} of the sessions signed in for this app process.
    results: the list the result joins (the report's flows unless this is a session sign-in). capture: called with
    the storage state after a sign-in whose every step passed. selectors: the sensitive elements blurred in the video
    and masked in screenshots (default: SENSITIVE_DEFAULTS)."""
    multi = 'actors' in flow
    # Recorded before anything runs, so it must not read as a pass: it becomes one only once the journey is set up
    # and its steps are about to run. A crash in the setup leaves it not checked.
    result = {'id': flow['id'], 'title': flow.get('title', flow['id']), 'status': 'not_checked', 'steps': flow['steps'],
              'error': SETUP_FAILED}
    if multi:
        result['actors'] = flow_actors(flow)
    if 'variant' in flow:
        result.update(journey=flow['journey'], viewport=flow['variant'], journey_viewports=flow['journey_viewports'])
    (report['flows'] if results is None else results).append(result)
    signed_in = flow_sessions(flow)
    if signed_in:
        result['signed_in'] = signed_in
        missing = sorted({name for name in signed_in.values() if name not in (states or {})})
        if missing:
            # Nothing about this journey was observed; the failed sign-in is reported on the session itself.
            result.update(status='not_checked', step_log=step_log(flow, 0), artifacts={}, accessibility=[], faults=[],
                          error=f'not checked: session {missing[0]} could not be signed in, so this journey did not run')
            save_report(out, report)
            return
    folder = out / flow['id']
    faults = Faults()
    clocks = Clocks(flow.get('server_time'))
    recorder = Capture(flow, multi)
    recorder.mark('journey_start', label=f'{flow["id"]} started')
    result['accessibility'] = []
    trace_path = lambda name: folder / (f'trace-{name}.zip' if multi else 'trace.zip')
    actors, expected = {}, []
    memory = {'root': root or Path.cwd(), 'secrets': {}, 'trace_cut': {}, 'trace_path': trace_path}
    selectors = sensitive_selectors(selectors or ())
    timeline = VideoTimeline(selectors)
    try:
        folder.mkdir()
        for name in flow_actors(flow):
            actors[name] = open_actor(browser, flow, folder, name, faults, clocks, origin,
                                      states[signed_in[name]] if name in signed_in else None, selectors,
                                      timeline.report, recorder)
            timeline.video_started(name)
        # A selector the browser cannot read would leave its elements unblurred and stop every screenshot: refused
        # before any step runs, as a setup error.
        invalid = apply_blur(next(iter(actors.values()))[1], selectors)[2]
        if invalid:
            raise ValueError(f'sensitive selector {invalid[0]!r} is not a CSS selector the browser can read; fix '
                             f'sensitive_selectors in {SENSITIVE_CONFIG}')
    except Exception as exc:
        for context, _ in actors.values():
            context.close()
        result.update(step_log=step_log(flow, 0), artifacts={}, faults=[], error=f'{SETUP_FAILED}: {exc}')
        save_report(out, report)
        raise
    result['status'] = 'pass'
    del result['error']
    index = done = 0
    failed_at = None
    try:
        for index, step in enumerate(flow['steps'], 1):
            faults.step = recorder.step = index
            faults.action = step['action']
            faults.navigating = tuple(step_actors(flow, step)) if step['action'] in NAVIGATIONS else ()
            recorder.mark('step_start', index, label=redact(describe_step(step), memory['secrets']),
                          **({'actor': ', '.join(step_actors(flow, step))} if multi else {}))
            timeline.begin(index, blur_all(actors, selectors)[0])
            try:
                run_step(step, index, flow, actors, origin, expect, faults, clocks, folder, axe_source, result, expected, memory)
            finally:
                faults.navigating = ()
            timeline.end(index, *blur_all(actors, selectors))
            for name in step_actors(flow, step):
                masked_screenshot(actors[name][1], str(folder / (f'step-{index}-{name}.png' if multi else f'step-{index}.png')),
                                  selectors)
            done = index
            recorder.mark('step_end', index, status='passed')
        for entry in expected:
            expect_status_events(faults.events, *entry)
        unexpected, unused = faults.resolve()
        if unexpected:
            raise AssertionError(f'Browser errors were observed ({len(unexpected)} not caused by an injected fault); inspect events.json')
        if unused:
            raise AssertionError('An injected fault never triggered, so its scenario was not exercised: ' + describe_step(unused[0]) + f' (declared at step {unused[0]["start"]})')
        if capture:
            try:
                capture(actors[DEFAULT_ACTOR][0].storage_state())    # kept in memory, never written to the run folder
            except Exception as exc:
                raise NotChecked(f'not checked: the signed-in state could not be read from the browser: {exc}')
    except KeyboardInterrupt as exc:
        # Ctrl-C or SIGTERM in the middle of the journey: what it did not reach was not checked.
        result['status'] = 'not_checked'
        failed_at = index if index > done else None
        result['error'] = f'Step {index}: not checked: ' + interrupted(exc)
        recorder.mark('failure', index or None, status='not checked', label=result['error'])
        raise
    except Exception as exc:
        result['status'] = 'fail'
        if isinstance(exc, NotChecked):
            # Errors seen before the step that could not run are still real findings.
            for entry in expected:
                expect_status_events(faults.events, *entry)
            if not faults.resolve()[0]:
                result['status'] = 'not_checked'
        failed_at = index if index > done else None
        who = f' [{", ".join(step_actors(flow, flow["steps"][index - 1]))}]' if multi and failed_at else ''
        result['error'] = redact(f'Step {index}{who}: {exc}', memory['secrets'])
        if failed_at:
            timeline.end(index, *blur_all(actors, selectors))
            recorder.mark('step_end', failed_at, status='not checked' if result['status'] == 'not_checked' else 'failed')
        recorder.mark('failure', failed_at, status=status_label(result['status']), label=result['error'])
        for name, (_, page) in actors.items():
            try:
                masked_screenshot(page, str(folder / (f'failure-{name}.png' if multi else 'failure.png')), selectors)
            except Exception:
                pass   # the failure is already recorded; a missing screenshot is visible in the artifact list
    finally:
        videos = {}
        for name, (context, page) in actors.items():
            if name in memory['trace_cut']:
                context.tracing.stop()      # the part before the secret was saved when the trace was cut
            else:
                context.tracing.stop(path=str(trace_path(name)))
        # Each video goes on until its context closes: one more check of each page, just before its context closes,
        # covers what the videos recorded after the last step's check (its screenshot, a failure screenshot, the
        # trace being saved, another actor's context closing). A lapse reported while closing counts too.
        final = True
        for name, (context, page) in actors.items():
            final = apply_blur(page, selectors)[0] and final
            video = page.video
            context.close()
            if multi and video:
                Path(video.path()).rename(folder / f'video-{name}.webm')
            if video:
                videos[name] = f'video-{name}.webm' if multi else Path(video.path()).name
        timeline.close(final)
        faults.resolve()
        result['faults'] = faults.summary()
        unchecked = write_denial_warnings(flow)
        warnings = faults.warnings() + clocks.warnings() + list(unchecked.values()) \
            + [w for w in map(frame_warning, result['accessibility']) if w]
        if warnings:
            result['warnings'] = warnings
        if any(s['action'] in ('clock_install', 'clock_advance') for s in flow['steps']):
            result['clock'] = clocks.summary()
        if any(s['action'] in ('press', 'focused') for s in flow['steps']):
            result.setdefault('notes', []).append(KEYBOARD_NOTE)
        result['step_log'] = step_log(flow, done, failed_at, clocks.flags, unchecked,
                                      'not checked' if result['status'] == 'not_checked' else 'failed')
        for gap in result.get('trace_gaps', []):
            for entry in result['step_log']:
                if entry['step'] >= gap['from_step'] and gap['actor'] in entry['actor'].split(', '):
                    entry['trace'] = 'not recorded'
        (folder / 'events.json').write_text(json.dumps(redact(faults.events, memory['secrets']), indent=2))
        (folder / 'steps.json').write_text(json.dumps(result['step_log'], indent=2))
        if videos:
            unblurred = [w for w, window in sorted(timeline.windows.items()) if not window['blurred']]
            if unblurred:
                result.setdefault('warnings', []).append(
                    f'Video: the blur of sensitive elements could not be confirmed at step {unblurred[0]}, so this '
                    'journey\'s video is never included in a shared export (docs/video.md)')
            elif not timeline.confirmed_to_end():
                result.setdefault('warnings', []).append(
                    'Video: the blur of sensitive elements could not be confirmed after the last step, up to the end '
                    'of the video, so this journey\'s video is never included in a shared export (docs/video.md)')
            (folder / TIMELINE).write_text(json.dumps(timeline.document(flow['id'], videos, result['step_log']), indent=2))
        try:
            version = browser.version
        except Exception:
            version = None
        result['captures'] = recorder.write(folder, index, lambda n: describe_step(flow['steps'][n - 1]), memory['secrets'],
                                           version if isinstance(version, str) else None)
        recorder.mark('journey_end', status=status_label(result['status']), label=f'{flow["id"]} ended: {status_label(result["status"])}')
        result['timeline'] = redact(recorder.timeline, memory['secrets'])
        (folder / CAPTURE_TIMELINE).write_text(json.dumps(result['timeline'], indent=2))
        result['artifacts'] = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
        save_report(out, report)


def sign_in(browser, expect, config, origin, out, report, axe_source, flows=None, tag=None, root=None, selectors=None):
    """Run each named sign-in that one of the given journeys (default: all selected) uses, once, and return
    {name: storage state} for those that passed. Each has its own evidence folder and its own entry under the
    report's sessions. tag: with per-flow isolation the sign-in is repeated for each app start, and the tag (the
    flow ID) keeps the evidence of each apart."""
    states = {}
    used = {}
    for flow in config['flows'] if flows is None else flows:
        for name in flow_sessions(flow).values():
            used.setdefault(name, []).append(flow['id'])
    for name, session in config.get('sessions', {}).items():
        if name not in used:
            continue
        entry = {'id': SESSION_PREFIX + name + (f'.{tag}' if tag else ''), 'title': session.get('title', f'Sign in as {name}'),
                 'steps': session['steps']}
        results = report.setdefault('sessions', [])
        run_flow(browser, expect, entry, origin, out, report, axe_source, results=results, root=root,
                 capture=lambda state, name=name: states.__setitem__(name, state), selectors=selectors)
        results[-1].update(name=name, used_by=used[name], note=SESSION_NOTE)
    save_report(out, report)
    return states


INSTALL_BROWSER = 'python3 -m playwright install chromium (or use --mode docker)'
NO_PLAYWRIGHT = ('Playwright is not installed in this Python: python3 -m pip install -r '
                 '.clickthrough/browser-requirements.txt && ' + INSTALL_BROWSER)
NO_DOCKER = 'Docker is not installed or not on PATH: start Docker, or run with --mode local (trusted code only)'
HEALTH_SECONDS = 20
ISOLATION = ('run', 'per_flow')
ISOLATION_NOTE = {'run': 'One app process and one data folder for the whole run: journeys see what earlier journeys left.',
                  'per_flow': 'A fresh app process and an empty data folder for each journey, so no journey depends on '
                              'another. Data the app keeps outside CT_DATA_DIR is not reset.'}


def start_app(config, root, out, log_name='server.log', data_dir=None):
    """Start the configured app and wait for its health check. Returns (process, open log file); the caller stops
    the process and closes the log."""
    import socket
    # Never adopt an already-running service as the configured application.
    address = urlparse(config['base_url'])
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', address.port)) == 0:
            raise ValueError('configured port already in use; choose an unused port')
    log = (out / log_name).open('w')
    process = None
    try:
        # CT_OWNER_TOKENS (set by ct.py run, ct-parallel and ct-watch) marks the app as the run's: if this check is
        # killed before it can stop the app, the runner that started it finds and stops the app by that mark.
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR', 'CT_OWNER_TOKENS') if k in os.environ}
        env.update(HOME=str(out), CT_DATA_DIR=str(data_dir or out / 'data'), PYTHONDONTWRITEBYTECODE='1')
        process = subprocess.Popen(config['start'], cwd=root, env=env, stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + HEALTH_SECONDS
        while True:
            if poll_held(process) is not None:
                raise ValueError(f'the application exited with status {process.returncode} before its health check '
                                 f'answered; its output is in {out / log_name}')
            try:
                with urllib.request.urlopen(config['base_url'] + '/health', timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ValueError(f'application health check timed out: {config["base_url"]}/health did not answer 200 '
                                 f'within {HEALTH_SECONDS} seconds. The start command must serve that route with status '
                                 f'200 on the configured port; its output is in {out / log_name}')
            time.sleep(.1)
    except BaseException:
        stop(process)
        log.close()
        raise
    return process, log


def launch(pw):
    try:
        return pw.chromium.launch()
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            raise ValueError('Chromium for this Playwright is not installed: ' + INSTALL_BROWSER)
        raise


def run_browser(config, root, out, report):
    try:
        from playwright.sync_api import sync_playwright, expect
    except ImportError:
        raise ValueError(NO_PLAYWRIGHT)
    axe_source = load_axe() if any(s['action'] == 'accessibility' for f in config['flows'] for s in f['steps']) else None
    origin = config['base_url']
    selectors = (report.get('blur') or {}).get('selectors')      # run() put the project's own there
    isolation = report['isolation'] = config.get('isolation', 'run')
    process = log = None
    try:
        if isolation == 'run':
            process, log = start_app(config, root, out)
        with sync_playwright() as pw:
            browser = launch(pw)
            if isolation == 'run':
                states = sign_in(browser, expect, config, origin, out, report, axe_source, root=root, selectors=selectors)
                for flow in config['flows']:
                    run_flow(browser, expect, flow, origin, out, report, axe_source, states, root=root, selectors=selectors)
            for flow in config['flows'] if isolation == 'per_flow' else []:
                # A fresh process and data folder per journey; sessions are signed in again on each fresh app.
                process, log = start_app(config, root, out, f'server-{flow["id"]}.log', out / 'data' / flow['id'])
                try:
                    states = sign_in(browser, expect, config, origin, out, report, axe_source, [flow], flow['id'], root,
                                     selectors)
                    run_flow(browser, expect, flow, origin, out, report, axe_source, states, root=root, selectors=selectors)
                finally:
                    stop(process)
                    log.close()
                    process = log = None
            browser.close()
    finally:
        stop(process)
        if log:
            log.close()


RUNNER_DIR = '.clickthrough-runner'
BUILD_HINT = ('build it once with: docker build -f .clickthrough/sandbox/Dockerfile -t clickthrough-browser:1.58.0 '
              '.clickthrough/sandbox (from the Clickthrough repository: docker build -f sandbox/Dockerfile '
              '-t clickthrough-browser:1.58.0 .)')


def runner_sha256():
    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


def stage_runner(stage):
    """Copy this runner and its vendored files into the project snapshot, so the container runs exactly the code
    that started it and never a copy baked into an older image. Returns the staged runner's SHA-256."""
    here = Path(__file__).resolve().parent
    target = Path(stage) / RUNNER_DIR
    if target.exists():
        raise ValueError(f'sandbox_files must not use the folder {RUNNER_DIR}: it is reserved for the runner')
    target.mkdir(parents=True)
    shutil.copyfile(here / 'ct_quick.py', target / 'ct_quick.py')
    if (here / 'vendor').is_dir():
        shutil.copytree(here / 'vendor', target / 'vendor')
    return hashlib.sha256((target / 'ct_quick.py').read_bytes()).hexdigest()


def image_id(image):
    """The local image's content ID, so a report says which image ran. Raises ValueError with the next step."""
    try:
        result = subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', image],
                                capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise ValueError(NO_DOCKER)
    except subprocess.TimeoutExpired:
        raise ValueError('Docker did not answer within 30 seconds: start Docker, or run with --mode local (trusted code only)')
    if result.returncode or not result.stdout.strip():
        raise ValueError(f'browser image {image} is not available: start Docker if it is not running, then {BUILD_HINT}')
    return result.stdout.strip()


MEMORY_LIMIT = '2g'
OUT_OF_MEMORY = f'stopped by the {MEMORY_LIMIT} memory limit: Docker killed a process in the container for running out of memory'


def out_of_memory(name):
    """True when Docker reports the named container was killed for running out of memory. False when it says not,
    or cannot say (the run is then judged by its results alone, as before)."""
    try:
        result = subprocess.run(['docker', 'inspect', '--format', '{{.State.OOMKilled}}', name],
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == 'true'


def docker_command(root, config, out, image, env_names=(), selectors=()):
    """env_names: variables read by value_env steps. Only the names go on the command line; docker reads each value
    from this process's environment, so a credential never appears in the argument list. selectors: the project's
    extra sensitive selectors, read on the host from .clickthrough/config.yaml and passed as an argument: the
    container's copy of the project holds only the configuration and its sandbox_files."""
    passed = [arg for name in env_names for arg in ('-e', name)]
    # --memory-swap equal to --memory: no swap on top, so the stated limit is the real one.
    # No --rm: the caller reads OOMKilled from the stopped container, then removes it with docker rm -f on every path.
    return ['docker', 'run', '--init', '--network=none', '--read-only', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--pids-limit=256', f'--memory={MEMORY_LIMIT}',
            f'--memory-swap={MEMORY_LIMIT}', '--cpus=2',
            '--shm-size=256m', '--tmpfs=/tmp:rw,nosuid,size=512m', f'--user={os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp', *passed,
            '-v', f'{root}:/project:ro', '-v', f'{out}:/evidence:rw', '-w', '/project', image,
            'python', f'/project/{RUNNER_DIR}/ct_quick.py', 'check', '--config', '/project/' + str(config.relative_to(root)),
            '--mode', 'local', '--sandboxed', '--output', '/evidence',
            *(['--sensitive-selectors', json.dumps(list(selectors))] if selectors else [])]


def mode_banner(sandboxed):
    """The line a browser run prints first: what it may reach. Inside the Docker sandbox the run is local to the
    container, which has no network and a read-only project; only a run started with --mode local is on the host."""
    if sandboxed:
        return 'DOCKER MODE: running inside the Docker sandbox (no network, read-only project).'
    return 'LOCAL MODE: executes trusted project code on this host; no OS network isolation.'


def verify(out):
    report = json.loads((out / 'summary.json').read_text())
    if report.get('status') != 'pass' or not report.get('flows'):
        raise ValueError('run is incomplete or did not pass')
    if report.get('selected_flows', len(report['flows'])) != len(report['flows']):
        raise ValueError('selected flow results are missing')
    for flow in report['flows'] + report.get('sessions', []):
        if flow.get('status') != 'pass':
            raise ValueError('flow did not pass')
        for name in flow.get('signed_in', {}).values():
            if not any(s.get('name') == name for s in report.get('sessions', [])):
                raise ValueError(f'missing the sign-in result for session {name}')
        for name in flow.get('journey_viewports', []):
            if not any(f.get('id') == f'{flow["journey"]}@{name}' for f in report['flows']):
                raise ValueError(f'missing the result of {flow["journey"]} at viewport {name}')
        artifacts = flow.get('artifacts', {})
        for suffix in ('.png', '.zip', '.webm', '.json'):
            if not any(p.endswith(suffix) for p in artifacts):
                raise ValueError('missing required browser evidence: ' + suffix)
        for actor in flow.get('actors', []):
            for name in (f'trace-{actor}.zip', f'video-{actor}.webm'):
                if not any(Path(p).name == name for p in artifacts):
                    raise ValueError(f'missing required browser evidence for actor {actor}: {name}')
        if report.get('capture'):
            # A run that declares capture has a HAR and a console log for every step and a timeline for every journey.
            names = {Path(p).name for p in artifacts}
            steps = len(flow.get('step_log') or flow.get('steps') or [])
            for name in [CAPTURE_TIMELINE] + [f'step-{n}{kind}' for n in range(1, steps + 1) for kind in ('.har', '.console.json')]:
                if name not in names:
                    raise ValueError(f'missing required browser evidence: {flow.get("id")}/{name}')
        for name, digest in artifacts.items():
            file = (out / name).resolve()
            if not file.is_relative_to(out.resolve()) or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                raise ValueError('missing or altered evidence: ' + name)


def one_flow_assertions(flow):
    """Assertions for one result (a journey, or one viewport variant of it)."""
    log = flow['step_log']
    stopped = next((e for e in log if e['status'] in ('failed', 'not checked')), None)
    out = []
    for entry, step in zip(log, flow['steps']):
        if step['action'] not in ASSERTIONS:
            continue
        item = {'expected': describe_step(step), 'step': entry['step'], 'passed': entry['status'] == 'done'}
        if entry['status'] == 'done':
            # What an accessibility step left undecided or unchecked stays on its assertion.
            axe = next((a for a in flow.get('accessibility', []) if a['step'] == entry['step']), None)
            item['observed'] = 'done' + (': ' + axe_line(axe) if axe and 'needs_review' in axe else '')
        elif entry['status'] in ('failed', 'not checked'):
            item['observed'] = flow.get('error') or entry['status']
        else:
            item['observed'] = f'not run: step {stopped["step"]} {stopped["status"]}' if stopped else 'not run'
        if entry['status'] in ('not checked', 'not run') and (stopped['status'] == 'not checked' if stopped
                                                               else flow['status'] == 'not_checked'):
            item['outcome'] = 'not_checked'
        if entry.get('flag'):
            item['flag'] = entry['flag']
        item.update({k: step[k] for k in ID_FIELDS if k in step})
        out.append(item)
    if flow['status'] != 'pass' and not any(not a['passed'] and a['observed'] == flow.get('error') for a in out):
        # A journey that stopped on a step that could not run (a click, a back with no history) is unverified, not a
        # product failure: the gate reads outcome, and without it this entry would count as an observed failure.
        out.append({'expected': f'journey {flow["id"]} runs to the end with no unexpected browser error and every injected '
                                'fault triggered', 'observed': flow.get('error') or flow['status'], 'passed': False,
                    **({'outcome': 'not_checked'} if flow['status'] == 'not_checked' else {})})
    # Recorded, not failed: clock flags stay on their assertion, unchecked frames on the accessibility assertion.
    flags = {f.get('message') for f in (flow.get('clock') or {}).get('flags', [])} \
        | {frame_warning(a) for a in flow.get('accessibility', [])}
    out += [{'expected': 'every declared scenario is exercised and checked', 'observed': 'warning: ' + w, 'passed': False}
            for w in flow.get('warnings', []) if w not in flags]
    return out


def flow_assertions(report, flow_id):
    """Observed assertions for one configured journey, in the form ct.py run expects in CT_ASSERTIONS_FILE.

    One per assertion step (passed only when the step was done), one for a flow that failed outside an assertion
    step (unexpected browser errors, a fault that never fired, a step that is not an assertion), one failing entry
    per warning other than a "browser clock only" flag (a declared scenario that was not exercised must not pass),
    and one for a run that ended in an error. A flagged step carries flag: "browser clock only"."""
    flows = [f for f in report.get('flows', []) if flow_id in (f.get('id'), f.get('journey'))]
    missing = {'expected': f'configured journey {flow_id} runs', 'passed': False,
               'observed': 'not run: ' + (report.get('error') or 'no result was recorded')}
    if not any(f.get('step_log') for f in flows):
        return [missing]
    out = [] if all(f.get('step_log') for f in flows) else [missing]
    for flow in flows:
        if flow.get('step_log'):
            # A journey run at several viewports contributes every variant's assertions, each labelled.
            label = f'[{flow["viewport"]["name"]}] ' if flow.get('viewport') else ''
            out += [dict(item, expected=label + item['expected']) for item in one_flow_assertions(flow)]
    present = {f.get('id') for f in flows}
    for name in (flows[0].get('journey_viewports', []) if flows else []):
        if f'{flow_id}@{name}' not in present:
            out.append({'expected': f'configured journey {flow_id} runs at viewport {name}', 'passed': False,
                        'observed': 'not run: no result was recorded for this viewport'})
    if report.get('status') == 'error':
        out.append({'expected': 'the configured run completes', 'observed': 'error: ' + str(report.get('error')), 'passed': False})
    if report.get('stopped_by'):
        out.append({'expected': f'the check runs within the {MEMORY_LIMIT} memory limit', 'observed': report['stopped_by'],
                    'passed': False})
    return out


def append_assertions(path, items):
    """Add to the runner's assertions file without losing what an earlier command wrote; refuse an invalid file."""
    import fcntl
    path = Path(path)
    with open(str(path) + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = []
        if path.exists() and path.read_text(encoding='utf-8').strip():
            try:
                existing = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:
                raise ValueError('CT_ASSERTIONS_FILE holds invalid JSON; refusing to overwrite it')
            if not isinstance(existing, list) or not all(isinstance(a, dict) and a.get('expected') and 'observed' in a
                                                         and type(a.get('passed')) is bool for a in existing):
                raise ValueError('CT_ASSERTIONS_FILE is not a list of assertions; refusing to overwrite it')
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(existing + items, stream, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def main(argv=None):
    """Exit status. 0: ok. 1: a finding (a journey failed; verify found a run that did not pass or evidence that is
    missing or altered). 2: could not run or bad input (setup and configuration errors, a refused command, a step
    that could not run, an infrastructure error). docs/quickstart.md has the table; a test keeps it true."""
    previous = stop_on_signals()
    try:
        return run(argv)
    except Finding as exc:
        print('Clickthrough: ' + str(exc), file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError) as exc:
        # A typo in clickthrough.json is not a failing product: setup errors are never exit 1.
        print('Clickthrough: ' + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt as exc:
        # Ctrl-C, SIGTERM or SIGHUP: the app was stopped on the way out; the run did not finish.
        print('Clickthrough: ' + interrupted(exc), file=sys.stderr)
        return 2
    finally:
        restore_signals(previous)


def run(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'check', 'verify'])
    parser.add_argument('--config', default='clickthrough.json')
    parser.add_argument('--mode', choices=['docker', 'local'], default='docker')
    parser.add_argument('--image', default='clickthrough-browser:1.58.0')
    parser.add_argument('--output')
    parser.add_argument('--compare')
    parser.add_argument('--flow', help='run one configured flow; partial coverage only')
    # Set by docker_command for the run inside the container, so its banner does not claim to be on the host.
    parser.add_argument('--sandboxed', action='store_true', help=argparse.SUPPRESS)
    # Set by docker_command: the project's extra sensitive selectors, read from .clickthrough/config.yaml on the host.
    parser.add_argument('--sensitive-selectors', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path.cwd().resolve()
    path = Path(args.config).resolve()
    # Under `ct.py run`: one configured journey per receipt, evidence inside the attempt folder.
    assertions_file = os.environ.get('CT_ASSERTIONS_FILE') if args.action == 'check' else None
    if assertions_file:
        if not args.flow:
            print('Clickthrough: CT_ASSERTIONS_FILE is set (a ct.py run receipt), so check needs --flow: one configured '
                  'journey per receipt. Nothing was run.', file=sys.stderr)
            return 2
    # `ct.py run --flow X` exports CT_FLOW_ID=X: evidence of another journey must never land on X's receipt.
    receipt_flow = os.environ.get('CT_FLOW_ID') if args.action == 'check' else None
    if receipt_flow and args.flow and args.flow != receipt_flow:
        print(f'Clickthrough: this command runs under ct.py run for flow {receipt_flow} (CT_FLOW_ID), but check was '
              f'given --flow {args.flow}. A journey is evidence only for the flow with the same ID. Nothing was run '
              'and nothing was written to the assertions file.', file=sys.stderr)
        return 2
    if assertions_file and not args.output and os.environ.get('CT_EVIDENCE_DIR'):
        args.output = str(Path(os.environ['CT_EVIDENCE_DIR']) / 'browser')
    if args.action == 'init':
        with path.open('x') as stream:
            json.dump({'version': 1, 'base_url': 'http://127.0.0.1:4318', 'start': ['python3', 'app.py'],
                       'flows': [{'id': 'F001', 'title': 'Homepage loads', 'steps': [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Your app title'}]}]}, stream, indent=2)
        print('Created ' + str(path) + '; edit the start command, port and expected behavior before running.')
        return 0
    if args.action == 'verify':
        folder = Path(args.output or '.')
        if not (folder / 'summary.json').is_file():
            raise ValueError(f'no summary.json in {folder}: pass --output with the folder of a finished check')
        try:
            verify(folder)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise Finding(str(exc))
        print('Recorded artifacts match their hashes. This does not certify assertion truth.')
        return 0
    if not path.is_file():
        raise ValueError(f'no {path.name} here: run python3 .clickthrough/bin/ct.py init, then edit it'
                         + ('' if args.config == 'clickthrough.json' else f' (looked for {path})'))
    try:
        config = read_config(path)
    except (TypeError, AttributeError):
        raise ValueError(f'{path.name} is malformed: flows must be objects with an id and a list of step objects')
    configured = [f['id'] for f in config['flows']]
    config['flows'] = expand_viewports(config['flows'])     # a journey with viewports is one result per viewport
    total_flows = len(config['flows'])
    if args.flow:
        config['flows'] = [f for f in config['flows'] if f.get('journey', f['id']) == args.flow]
        if not config['flows']:
            raise ValueError(f'unknown flow ID {args.flow}: {path.name} has ' + ', '.join(configured[:20]))
    unset = [name for name in secret_names(config) if not os.environ.get(name)]
    if unset:
        raise ValueError(f'value_env: the environment variable {unset[0]} is not set (or is empty); set it before '
                         'running, it is never read from a file')
    extra = (check_selectors(json.loads(args.sensitive_selectors), '--sensitive-selectors')
             if args.sensitive_selectors is not None else sensitive_config(root))
    source_files = {}
    # The selectors decide what the video and screenshots hide: their file is part of what the run is bound to.
    listed = [SENSITIVE_CONFIG] if args.sensitive_selectors is None and (root / SENSITIVE_CONFIG).is_file() else []
    for name in [str(path.relative_to(root)), *config.get('sandbox_files', []), *listed]:
        file = (root / name).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise ValueError('declared source file is missing or outside the project')
        source_files[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    previous = json.loads(Path(args.compare).read_text()) if args.compare else None
    if not path.is_relative_to(root):
        raise ValueError('config must be inside the project')
    out = Path(args.output).resolve() if args.output else root / '.clickthrough/runs' / ('browser-' + uuid.uuid4().hex)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    if list(out.iterdir()):
        raise ValueError('output directory must be empty; prior evidence is never overwritten')
    started = time.monotonic()
    report = {'run_id': uuid.uuid4().hex, 'recorded_at': datetime.now(timezone.utc).isoformat(), 'source_files': source_files, 'version': 1, 'status': 'running', 'mode': args.mode, 'config_sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'flows': [], 'configured_flows': total_flows, 'selected_flows': len(config['flows']), 'config_file': str(path.relative_to(root)), 'runner_sha256': runner_sha256(),
              'blur': {'selectors': sensitive_selectors(extra), 'style': BLUR_STYLE, 'screenshot_mask': True},
              'capture': {'network': 'HAR ' + HAR_VERSION, 'console': True, 'timeline': True, 'note': CAPTURE_NOTE}}
    if args.mode == 'docker':
        # Explicitly prebuilt image: no installs or credential forwarding during execution.
        snapshot = tempfile.TemporaryDirectory(prefix='ct-project-')
        stage = Path(snapshot.name)
        for name in [*config.get('sandbox_files', []), str(path.relative_to(root))]:
            source = (root / name).resolve()
            if not source.is_relative_to(root) or not source.is_file() or Path(name).is_absolute():
                raise ValueError('sandbox_files must name project-relative files inside the project')
            dest = stage / source.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        staged = stage_runner(stage)
        command = docker_command(stage, stage / path.relative_to(root), out, args.image, secret_names(config), extra)
        if args.flow:
            command += ['--flow', args.flow]
        name = 'ct-quick-' + uuid.uuid4().hex
        command[2:2] = ['--name', name]
        try:
            image = image_id(args.image)
            result = subprocess.run(command, timeout=600)
            killed = out_of_memory(name)
            if not killed and not (out / 'summary.json').exists():
                raise ValueError(f'the sandbox produced no results; check that Docker is running and the image is current: {BUILD_HINT}')
            if (out / 'summary.json').exists():
                report = json.loads((out / 'summary.json').read_text())
                # The container got the selectors, not their file: the host's hash of it is part of what ran.
                if SENSITIVE_CONFIG in source_files and isinstance(report.get('source_files'), dict):
                    report['source_files'][SENSITIVE_CONFIG] = source_files[SENSITIVE_CONFIG]
            report.update(mode='docker', image=args.image, image_id=image)
            if killed:
                # Observed by this runner, not the run inside: a memory kill is a failure with its cause named.
                report.update(status='fail', error=OUT_OF_MEMORY, stopped_by=OUT_OF_MEMORY)
                if (out / 'summary.json').exists() and report.get('runner_sha256') != staged:
                    report['error'] += ('; the results also came from another runner (expected runner_sha256 '
                                        f'{staged}, the results say {report.get("runner_sha256")})')
            elif report.get('runner_sha256') != staged:
                # Results from any other runner, such as a copy baked into the image, are not this pack's results.
                report.update(status='error', error='the sandbox did not run the runner that started it '
                              f'(expected runner_sha256 {staged}, the results say {report.get("runner_sha256")})')
            elif result.returncode and report['status'] == 'pass':
                report.update(status='error', error='sandbox exited unsuccessfully')
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            report.update(status='error', error=str(exc))
        except KeyboardInterrupt as exc:
            report.update(status='error', error=interrupted(exc))
            save_report(out, report)
            raise
        finally:
            try:
                subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                pass
            snapshot.cleanup()
    else:
        print(mode_banner(args.sandboxed), flush=True)
        try:
            run_browser(config, root, out, report)
            report['status'] = run_status(report['flows'] + report.get('sessions', []))
        except Exception as exc:
            report.update(status='error', error=str(exc))
        except KeyboardInterrupt as exc:
            # run_browser stopped the app's process group on the way out.
            report.update(status='error', error=interrupted(exc))
            save_report(out, report)
            raise
    report['duration_seconds'] = round(time.monotonic() - started, 2)
    for name, digest in source_files.items():
        file = root / name
        if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            report.update(status='error', error='Declared source changed during execution: ' + name)
    if previous:
        report['changes'] = compare(report, previous)
        report['comparison_note'] = 'Statuses only; changed requirements or environments can explain differences.'
    save_report(out, report)
    if report['status'] == 'pass':
        verify(out)
    if assertions_file:
        append_assertions(assertions_file, flow_assertions(report, args.flow))
    if report['status'] == 'error' and report.get('error'):
        # Said where it is seen, not only in the report: why the check could not run (an app that did not start).
        print('Clickthrough: ' + str(report['error']), file=sys.stderr)
    print(str(out / 'report.html'))
    # 1 is an observed failure; a run with a step that could not run (not_checked) or an error is 2.
    return 0 if report['status'] == 'pass' else (1 if report['status'] == 'fail' else 2)


if __name__ == '__main__':
    sys.exit(main())
