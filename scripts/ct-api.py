#!/usr/bin/env python3
"""List the API a product was seen to serve in captured traffic, and export it as OpenAPI 3.1.

Usage:
    python3 ct-api.py [PROJECT] [--har FILE_OR_FOLDER ...] [--host HOST ...] [--json] [--out FILE] [--openapi FILE]

Reads the HAR files under .clickthrough/runs/ (the run folders `ct.py check` and `ct.py run` create; a HAR saved
there as a trace capture is read, neither tool records HAR itself) and any HAR given with --har (exported from
browser developer tools, a proxy or another recorder), and lists one endpoint per method and normalised path (/orders/42 and /orders/7 are GET /orders/{param}) with the statuses seen, the number
of requests and the query parameter names. Static files, CORS preflights and other hosts are left out and counted.
--openapi writes the HTTP endpoints as an OpenAPI 3.1 document: what the runs exercised, not a contract.

To put the endpoints into the inventory next to the static scan, with the differences both ways, use
`ct-inventory.py` (it reads the same traffic). Nothing is fetched; no writes outside --out and --openapi.
See docs/api-from-traffic.md.
"""
import argparse
import json
import os
import sys

import ct_traffic


def markdown(observed, name):
    out = [f"# API observed in traffic: {name}", "",
           f"{len(observed['endpoints'])} endpoints from {len(observed['files'])} HAR file(s). Only what the "
           "captured runs exercised: an endpoint no run called is not here.", "",
           "| Method | Path | Statuses | Requests | Query parameters |", "|---|---|---|---|---|"]
    for e in observed["endpoints"]:
        method = "PAGE" if e["kind"] == "page" else e["method"]
        statuses = (", ".join(map(str, e["statuses"])) or "none") + (f" ({e['failed']} without a response)" if e["failed"] else "")
        out.append(f"| {method} | `{e['path']}` | {statuses} | {e['count']} | "
                   f"{', '.join(e['query']) or '-'} |")
    left_out = ", ".join(f"{n} {why}" for why, n in observed["skipped"].items())
    if left_out:
        out += ["", f"Left out: {left_out}."]
    if observed["other_hosts"]:
        out += ["", "Requests to other hosts, not listed: "
                + ", ".join(f"{h} ({n})" for h, n in observed["other_hosts"].items())
                + " (give --host for each host that is the product's)."]
    note = ct_traffic.host_note(observed)
    if note:
        out += ["", note]
    if observed["problems"]:
        out += ["", "## HAR files that cannot be read", ""]
        out += [f"- {p['path']}: {p['reason']}" for p in observed["problems"]]
    return "\n".join(out) + "\n"


def write_new(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--har", action="append", default=[], metavar="FILE",
                        help="a HAR file, or a folder of them, besides those of the project's runs")
    parser.add_argument("--no-runs", action="store_true", help="read only the files given with --har")
    parser.add_argument("--host", action="append", default=[],
                        help="a host (name[:port]) of the product; default: the hosts that served pages, else those of this machine")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    parser.add_argument("--out", help="write the list to this file")
    parser.add_argument("--openapi", metavar="FILE", help="also write the HTTP endpoints as an OpenAPI 3.1 JSON document")
    args = parser.parse_args()
    root = os.path.abspath(args.project)
    if not os.path.isdir(root):
        sys.exit(f"Not a folder: {root}")
    for path in args.har:
        if not os.path.exists(path):
            parser.error(f"no such HAR file or folder: {path}")
    if args.no_runs and not args.har:
        parser.error("--no-runs needs --har: there would be no traffic to read")
    observed = ct_traffic.observe(root, args.har, runs=not args.no_runs, hosts=args.host)
    if not observed["files"] and not observed["problems"]:
        print("No captured traffic: no HAR file under .clickthrough/runs/ and none given with --har.", file=sys.stderr)
    name = os.path.basename(root)
    if args.openapi:
        document = ct_traffic.openapi(observed, name)
        write_new(args.openapi, json.dumps(document, indent=2) + "\n")
        print(f"Wrote {args.openapi}: {len(document['paths'])} paths", file=sys.stderr)
    text = json.dumps({"version": 1, **observed}, indent=2) + "\n" if args.json else markdown(observed, name)
    text = text.encode("utf-8", "backslashreplace").decode("utf-8")
    if args.out:
        write_new(args.out, text)
        print(f"Wrote {args.out}: {len(observed['endpoints'])} endpoints")
    else:
        sys.stdout.write(text)
    return 1 if observed["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
