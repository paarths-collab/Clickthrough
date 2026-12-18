#!/usr/bin/env python3
"""Write a deterministic generated web app of a given size, for scale benchmarks (SPEC scenario 13).

  large-fixture.py OUT --routes 1000

The app: Express-style route files with 20 routes each (GET list/item, POST, PUT, DELETE in turn), one page per
10 routes that calls them with fetch and links to the next page, a shared helper every route file requires, and a
server.js that loads them. The same --routes always gives the same bytes. Nothing runs it; it exists to be read.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
from pathlib import Path
import sys

METHODS = ('get', 'post', 'put', 'delete')


def generate(root, routes):
    """Write the app under `root` (created); return {'routes', 'route_files', 'pages', 'files'}."""
    if routes < 20 or routes % 20:
        raise ValueError('--routes must be a positive multiple of 20')
    root = Path(root)
    (root / 'src').mkdir(parents=True, exist_ok=True)
    (root / 'public').mkdir(parents=True, exist_ok=True)
    files = routes // 20
    pages = routes // 10
    (root / 'src' / 'shared.js').write_text('module.exports = { load: (id) => ({ id }), save: (x) => x };\n')
    for f in range(files):
        rows = ['const express = require("express");', 'const shared = require("./shared");',
                'const router = express.Router();']
        for r in range(20):
            method = METHODS[r % 4]
            path = '/api/r%d/item%d' % (f, r) + ('/:id' if method in ('put', 'delete') or r % 8 == 1 else '')
            rows.append('router.%s("%s", (req, res) => res.json(shared.load(req.params.id)));' % (method, path))
        rows.append('module.exports = router;')
        (root / 'src' / ('routes%04d.js' % f)).write_text('\n'.join(rows) + '\n')
    for p in range(pages):
        f, first = p // 2, (p % 2) * 10
        calls = []
        for r in range(first, first + 10):
            method = METHODS[r % 4]
            path = '/api/r%d/item%d' % (f, r) + ('/7' if method in ('put', 'delete') or r % 8 == 1 else '')
            calls.append("fetch('%s', { method: '%s' });" % (path, method.upper()))
        (root / 'public' / ('p%04d.html' % p)).write_text(
            "<html><body><a href='p%04d.html'>next</a><script>\n%s\n</script></body></html>\n"
            % ((p + 1) % pages, '\n'.join(calls)))
    loads = '\n'.join('app.use(require("./src/routes%04d"));' % f for f in range(files))
    (root / 'server.js').write_text('const express = require("express");\nconst app = express();\n'
                                    'app.use(express.static("public"));\n%s\napp.listen(process.env.PORT);\n' % loads)
    (root / 'package.json').write_text('{"name": "large-fixture", "private": true, "main": "server.js"}\n')
    return {'routes': routes, 'route_files': files, 'pages': pages, 'files': files + pages + 3}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('out')
    parser.add_argument('--routes', type=int, default=1000)
    args = parser.parse_args(argv)
    if Path(args.out).exists():
        print('large-fixture: %s already exists' % args.out, file=sys.stderr)
        return 2
    try:
        print(generate(args.out, args.routes))
    except ValueError as error:
        print('large-fixture: %s' % error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
