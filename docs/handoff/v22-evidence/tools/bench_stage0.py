#!/usr/bin/env python3
"""Stage-0 deterministic local baseline for ClickThrough v2.2 (no model calls).

Usage: python3 bench_stage0.py PACK_ROOT OUT_JSON [--runs N] [--label LABEL]

For sample-app and sample-app-hard: copy to a fresh temp dir, git init + commit,
install the pack (install.sh both, as tests/ci_fixture.py does), commit, then measure:
  - ct-inventory.py --json wall time (monotonic, fresh process each run), first run and repeats
  - wall time after a one-file change (each run changes the file again)
  - files walked / files read by the scanner (in-process instrumentation)
  - output bytes and tokens (ESTIMATE: chars/4; no tokenizer installed)
  - peak RSS per child (os.wait4)
  - MCP tools/list response size (the installed ct-mcp.py, default read-only config)
  - skill file sizes (ct-discover, ct-run, ct-fix, ct-ready-check)
  - ct-affected.py time for change sets on sample-app-hard, with the helpline registry
If the pack has ct-graph.py (candidate), also times `ct-graph.py build` cold / unchanged / one-file change.
"""
import argparse
import importlib.util
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ENV = dict(os.environ, GIT_AUTHOR_NAME="Bench", GIT_AUTHOR_EMAIL="bench@example.com",
           GIT_COMMITTER_NAME="Bench", GIT_COMMITTER_EMAIL="bench@example.com",
           GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
for k in ("NODE_OPTIONS", "NODE_PATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS"):
    ENV.pop(k, None)
ENV["CT_LOADED"] = "1"


def est_tokens(n_chars):
    return round(n_chars / 4)


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=ENV)


def timed(cmd, cwd):
    """(elapsed seconds, peak RSS KiB of this child, stdout bytes, returncode, stderr) for one fresh child process."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.monotonic()
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=out, stderr=err, env=ENV)
        _, status, usage = os.wait4(proc.pid, 0)
        elapsed = time.monotonic() - start
        proc.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        return elapsed, usage.ru_maxrss, out.read(), proc.returncode, err.read()


def pct(values, p):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summary(values):
    return {"n": len(values), "p50_s": round(pct(values, 50), 4), "p95_s": round(pct(values, 95), 4),
            "min_s": round(min(values), 4), "max_s": round(max(values), 4),
            "mean_s": round(statistics.mean(values), 4)}


def workspace(pack, app):
    tmp = Path(tempfile.mkdtemp(prefix="ct-bench-"))
    root = tmp / app
    shutil.copytree(pack / app, root, ignore=shutil.ignore_patterns("node_modules", "*.db*"))
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "product")
    out = subprocess.run(["bash", str(pack / "install.sh"), "both", str(root)], cwd=root, capture_output=True, env=ENV)
    if out.returncode:
        raise SystemExit(out.stderr.decode()[-2000:])
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "install")
    return tmp, root


def scan_counts(root):
    """Files walked and files read by ct-inventory.scan, by instrumenting its helpers in-process."""
    spec = importlib.util.spec_from_file_location("ct_inv_bench", root / ".clickthrough/bin/ct-inventory.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(root / ".clickthrough/bin"))
    spec.loader.exec_module(mod)
    counts = {"walked": 0, "read": 0}
    real_regular, real_read = mod.regular_file, mod.read_lines

    def regular(path):
        counts["walked"] += 1
        return real_regular(path)

    def read(path, rel, diagnostics):
        counts["read"] += 1
        return real_read(path, rel, diagnostics)
    mod.regular_file, mod.read_lines = regular, read
    t = time.monotonic()
    items = mod.scan(str(root), [])
    counts["in_process_scan_s"] = round(time.monotonic() - t, 4)
    counts["items"] = len(items)
    sys.path.pop(0)
    return counts


def mcp_tools_list(root):
    server = root / ".clickthrough/bin/ct-mcp.py"
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "bench", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.run([sys.executable, str(server), "--project", str(root)], cwd=root,
                          input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True,
                          env=ENV, timeout=60)
    for line in proc.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == 2:
            tools = msg["result"]["tools"]
            text = json.dumps(msg["result"], separators=(",", ":"))
            return {"tools": len(tools), "names": [t["name"] for t in tools], "bytes": len(text.encode()),
                    "tokens_estimate": est_tokens(len(text))}
    return {"error": proc.stderr[-500:]}


def bump(path, n):
    with open(path, "a", encoding="utf-8") as h:
        h.write(f"\n// bench change {n}\n")


def measure_inventory(root, runs, script="ct-inventory.py", args=("--json",)):
    cmd = [sys.executable, str(root / ".clickthrough/bin" / script), *args]
    first = timed(cmd, root)
    repeat = [timed(cmd, root) for _ in range(runs)]
    changed = []
    target = root / "server.js"
    for n in range(runs):
        bump(target, n)
        changed.append(timed(cmd, root))
    git(root, "checkout", "--", "server.js")
    out = first[2]
    return {
        "command": " ".join([".clickthrough/bin/" + script, *args]),
        "first_run_s": round(first[0], 4),
        "repeat_unchanged": summary([r[0] for r in repeat]),
        "after_one_file_change": summary([r[0] for r in changed]),
        "output_bytes": len(out),
        "output_tokens_estimate": est_tokens(len(out.decode("utf-8", "replace"))),
        "peak_rss_kib": max(r[1] for r in [first] + repeat + changed),
        "exit_codes": sorted({r[3] for r in [first] + repeat + changed}),
    }, out


def measure_graph(root, runs):
    script = root / ".clickthrough/bin/ct-graph.py"
    if not script.exists():
        return None
    cmd = [sys.executable, str(script), "--project", str(root), "build"]
    folder = root / ".clickthrough/graph"
    graph = folder / "graph.json"
    cold = []
    for _ in range(runs):
        shutil.rmtree(folder, ignore_errors=True)
        cold.append(timed(cmd, root))
    unchanged = [timed(cmd, root) for _ in range(runs)]
    changed = []
    for n in range(runs):
        bump(root / "server.js", n)
        changed.append(timed(cmd, root))
    git(root, "checkout", "--", "server.js")
    timed(cmd, root)
    queries = {}
    for name, args in (("show", ["show", "screen:/"]), ("neighbors_depth2", ["neighbors", "screen:/", "--depth", "2"]),
                       ("gaps", ["gaps"]), ("status", ["status"])):
        rows = [timed([sys.executable, str(script), "--project", str(root), *args], root) for _ in range(runs)]
        queries[name] = {"time": summary([r[0] for r in rows]), "output_bytes": len(rows[-1][2]),
                         "output_tokens_estimate": est_tokens(len(rows[-1][2])), "exit": rows[-1][3]}
    stats = lambda r: json.loads(r[2].decode()).get("stats") if r[3] == 0 else {"error": r[4].decode()[-500:]}
    return {"cold": summary([r[0] for r in cold]), "unchanged": summary([r[0] for r in unchanged]),
            "one_file_change": summary([r[0] for r in changed]),
            "cold_stats": stats(cold[-1]), "unchanged_stats": stats(unchanged[-1]), "change_stats": stats(changed[-1]),
            "graph_bytes": graph.stat().st_size if graph.exists() else None,
            "cache_bytes": sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and p.name != "graph.json"),
            "peak_rss_kib": max(r[1] for r in cold + unchanged + changed), "cli_queries": queries}


def measure_affected(pack, root, runs):
    registry = pack / "experiment/results/helpline-treatment-1/flows.yaml"
    shutil.copy(registry, root / ".clickthrough/flows.yaml")
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "registry")
    git(root, "tag", "-f", "base")
    results = {}
    for patch in sorted((pack / "experiment/change-sets").glob("*.patch")):
        applied = subprocess.run(["git", "-C", str(root), "apply", str(patch)], capture_output=True, env=ENV)
        if applied.returncode:
            results[patch.stem] = {"error": "patch did not apply"}
            continue
        cmd = [sys.executable, str(root / ".clickthrough/bin/ct-affected.py"), "--base", "base", "--project", str(root), "--json"]
        rows = [timed(cmd, root) for _ in range(runs)]
        report = json.loads(rows[-1][2].decode())
        graph_cmd = [sys.executable, str(root / ".clickthrough/bin/ct-graph.py"), "--project", str(root), "impact", "--base", "base"]
        graph_part = None
        if (root / ".clickthrough/bin/ct-graph.py").exists():
            timed([sys.executable, str(root / ".clickthrough/bin/ct-graph.py"), "--project", str(root), "build"], root)
            grows = [timed(graph_cmd, root) for _ in range(runs)]
            g = json.loads(grows[-1][2].decode())
            graph_part = {"time": summary([r[0] for r in grows]), "run_all": g.get("run_all"),
                          "flows_to_run": len(g.get("flows_to_run") or []), "added_by_graph": len(g.get("added_by_graph") or []),
                          "attribution": g.get("attribution"), "superset_of_ct_affected": set(report["flows_to_run"] or []) <= set(g.get("flows_to_run") or []),
                          "output_bytes": len(grows[-1][2]), "output_tokens_estimate": est_tokens(len(grows[-1][2]))}
        results[patch.stem] = {"graph_impact": graph_part, "time": summary([r[0] for r in rows]), "verdict": report["verdict"],
                               "run_all": report["run_all"], "flows_to_run": len(report["flows_to_run"] or []),
                               "output_bytes": len(rows[-1][2]), "output_tokens_estimate": est_tokens(len(rows[-1][2]))}
        git(root, "checkout", "--", ".")
        git(root, "clean", "-fdq", "--", ".", ":!.clickthrough")
    return results


def large_fixture(pack, runs):
    """2,000 Express routes in 100 files and 200 pages calling them; inventory vs graph build, cold/warm/one file."""
    tmp = Path(tempfile.mkdtemp(prefix="ct-bench-large-"))
    root = tmp / "large"
    try:
        for f in range(100):
            rows = ['const express = require("express");', 'const app = express();']
            rows += ['app.get("/r%d/item%d/:id", (req, res) => res.send("ok"));' % (f, r) for r in range(20)]
            (root / "src").mkdir(parents=True, exist_ok=True)
            (root / "src" / ("routes%03d.js" % f)).write_text("\n".join(rows) + "\n")
        (root / "public").mkdir(parents=True, exist_ok=True)
        for p in range(200):
            (root / "public" / ("p%03d.html" % p)).write_text(
                "<a href='p%03d.html'>n</a><script>api('GET', '/r%d/item%d/7');</script>\n" % ((p + 1) % 200, p % 100, p % 20))
        (root / "server.js").write_text("// entry\n")
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "product")
        out = subprocess.run(["bash", str(pack / "install.sh"), "both", str(root)], cwd=root, capture_output=True, env=ENV)
        if out.returncode:
            raise SystemExit(out.stderr.decode()[-2000:])
        git(root, "add", "-A")
        git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "install")
        inv, out = measure_inventory(root, runs)
        inv["files"] = scan_counts(root)
        return {"files": 301, "routes": 2000, "pages": 200, "inventory": inv, "graph": measure_graph(root, runs)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pack")
    ap.add_argument("out")
    ap.add_argument("--runs", type=int, default=7)
    ap.add_argument("--label", default="baseline")
    a = ap.parse_args()
    pack = Path(a.pack).resolve()
    head = subprocess.run(["git", "-C", str(pack), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "-C", str(pack), "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
    result = {"label": a.label, "pack_commit": head, "pack_dirty": dirty, "runs": a.runs,
              "environment": {"python": platform.python_version(), "platform": platform.platform(),
                              "cpus": os.cpu_count(), "git": subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()},
              "token_method": "ESTIMATE: characters/4 (no tokenizer installed; tiktoken unavailable)",
              "timing_method": "time.monotonic around a fresh child process (includes interpreter start-up); "
                               "OS page cache not dropped, so 'first run' is first-process, not cold-disk",
              "apps": {}}
    skills = {}
    for name in ("ct-discover", "ct-run", "ct-fix", "ct-ready-check"):
        p = pack / "skills" / name / "SKILL.md"
        text = p.read_text(encoding="utf-8")
        skills[name] = {"bytes": len(text.encode()), "tokens_estimate": est_tokens(len(text))}
    result["skills"] = skills
    for app in ("sample-app", "sample-app-hard"):
        tmp, root = workspace(pack, app)
        try:
            inv, out = measure_inventory(root, a.runs)
            inv["files"] = scan_counts(root)
            data = json.loads(out)
            inv["items"] = len(data["items"])
            entry = {"inventory": inv, "mcp_tools_list": mcp_tools_list(root)}
            entry["graph"] = measure_graph(root, a.runs)
            if app == "sample-app-hard":
                entry["affected"] = measure_affected(pack, root, max(3, a.runs // 2))
            result["apps"][app] = entry
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    result["large_fixture"] = large_fixture(pack, a.runs)
    Path(a.out).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
