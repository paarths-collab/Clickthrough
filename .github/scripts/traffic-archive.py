#!/usr/bin/env python3
"""Keep this repository's GitHub traffic numbers past GitHub's 14-day window.

GitHub only reports the last 14 days of clones and views. This script fetches
them and merges them into a JSON file, one entry per day. Next to each day it
records how many GitHub Actions runs and jobs started that day. Every job that
checks out the repository counts as a clone, so you can see how much of a
day's clone count is this repository's own CI.

    traffic-archive.py --repo OWNER/NAME --out traffic.json

Environment:
  TRAFFIC_TOKEN   token that may read traffic (classic: `repo` scope;
                  fine-grained: "Administration: read" on this repository).
                  The workflow's own GITHUB_TOKEN cannot read traffic.
  GITHUB_TOKEN    token for the Actions API (runs and jobs). Optional; falls
                  back to TRAFFIC_TOKEN.

A day keeps the newest numbers fetched for it. Once it leaves GitHub's window,
it keeps the last numbers seen. Referrers and popular paths are only reported
as 14-day totals, so they are stored as a snapshot per fetch date.
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
# Runs created on a day can still be re-run (new job attempts) for a while, so
# CI counts for the most recent days are recounted on every fetch.
RECOUNT_DAYS = 3


def get(path, token):
    request = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "traffic-archive",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def day_of(timestamp):
    return timestamp[:10]


def merge_daily(days, clones, views):
    """Merge GitHub's clones and views responses into `days` (date -> entry)."""
    for item in clones.get("clones", []):
        entry = days.setdefault(day_of(item["timestamp"]), {})
        entry["clones"] = item["count"]
        entry["clone_uniques"] = item["uniques"]
    for item in views.get("views", []):
        entry = days.setdefault(day_of(item["timestamp"]), {})
        entry["views"] = item["count"]
        entry["view_uniques"] = item["uniques"]
    return days


def days_needing_ci_count(days, today):
    recent = {(today - dt.timedelta(days=n)).isoformat() for n in range(RECOUNT_DAYS)}
    return sorted(day for day, entry in days.items() if "ci_runs" not in entry or day in recent)


def count_ci(repo, day, token):
    """Return (runs, jobs) for workflow runs created on `day`, counting every job attempt."""
    runs = []
    page = 1
    while True:
        data = get(f"/repos/{repo}/actions/runs?created={day}&per_page=100&page={page}", token)
        runs.extend(data.get("workflow_runs", []))
        if len(runs) >= data.get("total_count", 0) or not data.get("workflow_runs"):
            break
        page += 1
    jobs = 0
    for run in runs:
        jobs += get(f"/repos/{repo}/actions/runs/{run['id']}/jobs?filter=all&per_page=1", token).get("total_count", 0)
    return len(runs), jobs


def load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--out", required=True, help="JSON file to merge into (created if missing)")
    args = parser.parse_args(argv)

    traffic_token = os.environ.get("TRAFFIC_TOKEN", "")
    if not traffic_token:
        print("::error title=TRAFFIC_TOKEN missing::Add a repository secret named TRAFFIC_TOKEN that can read "
              "traffic (fine-grained token with 'Administration: read' on this repository). "
              "See .github/workflows/traffic-archive.yml.")
        return 1
    actions_token = os.environ.get("GITHUB_TOKEN") or traffic_token

    try:
        clones = get(f"/repos/{args.repo}/traffic/clones", traffic_token)
        views = get(f"/repos/{args.repo}/traffic/views", traffic_token)
        referrers = get(f"/repos/{args.repo}/traffic/popular/referrers", traffic_token)
        paths = get(f"/repos/{args.repo}/traffic/popular/paths", traffic_token)
    except urllib.error.HTTPError as error:
        print(f"::error title=Cannot read traffic::GitHub answered {error.code} for the traffic API. "
              "TRAFFIC_TOKEN needs push access or 'Administration: read' on this repository.")
        return 1

    archive = load(args.out)
    days = merge_daily(archive.get("days", {}), clones, views)
    today = dt.datetime.now(dt.timezone.utc).date()
    for day in days_needing_ci_count(days, today):
        try:
            days[day]["ci_runs"], days[day]["ci_jobs"] = count_ci(args.repo, day, actions_token)
        except urllib.error.HTTPError as error:
            print(f"::warning::Could not count CI runs for {day} (HTTP {error.code}); will retry next time.")

    stamp = today.isoformat()
    archive = {
        "repo": args.repo,
        "updated": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "note": "clones and views are per UTC day from GitHub. ci_jobs is the number of GitHub Actions "
                "job attempts started that day; each checkout counts as a clone, including this archive's own.",
        "days": dict(sorted(days.items())),
        "referrers": {**archive.get("referrers", {}), stamp: referrers},
        "paths": {**archive.get("paths", {}), stamp: paths},
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(archive, handle, indent=2, sort_keys=False)
        handle.write("\n")
    total = sum(e.get("clones", 0) for e in days.values())
    print(f"Archived {len(days)} days ({total} clones in total) to {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
