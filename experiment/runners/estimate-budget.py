#!/usr/bin/env python3
"""Worst-case spend and wall-clock time of a benchmark, from its caps alone. Spends nothing.

  estimate-budget.py --runs 3 --conditions 2 --max-run-usd 5 --timeout 3600 --concurrency 2 [--json]

The bound is the cap, not a guess at token prices: every run is assumed to spend its whole
--max-run-usd and to last its whole --timeout. The real numbers are lower, but only these are
guaranteed by the settings. Two caveats are printed with the result:

- Claude Code checks --max-budget-usd after each model response, so one run can pass the cap by
  the cost of the response that crossed it (and of subagents still running). run-cohort.py stops
  the cohort after such a run, so the cohort overshoots by at most that once.
- run-cohort.py runs one session at a time. The concurrent figure is for running several cohorts
  (or several machines) side by side; it is not something run-cohort.py does by itself.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
import json
import math
import sys


def estimate(runs, conditions, max_run_usd, timeout, concurrency):
    total = runs * conditions
    waves = math.ceil(total / concurrency)
    return {
        'runs_total': total,
        'worst_case_usd': round(total * max_run_usd, 2),
        'serial_hours': round(total * timeout / 3600, 2),
        'concurrency': concurrency,
        'concurrent_hours': round(waves * timeout / 3600, 2),
        'definition': ('worst_case_usd = runs x conditions x max_run_usd; serial_hours = runs x conditions x timeout; '
                       'concurrent_hours = ceil(runs x conditions / concurrency) x timeout. Every run is assumed to '
                       'use its whole cap and its whole timeout.'),
        'caveats': ['A run can pass --max-run-usd by the cost of the one model response that crossed it; '
                    'run-cohort.py stops the cohort after such a run.',
                    'run-cohort.py runs sessions one at a time; the concurrent figure assumes several cohorts or '
                    'machines side by side.'],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--runs', type=int, required=True, help='runs per condition')
    parser.add_argument('--conditions', type=int, required=True, help='number of conditions compared')
    parser.add_argument('--max-run-usd', type=float, required=True, help='cost cap per run')
    parser.add_argument('--timeout', type=float, required=True, help='seconds per run')
    parser.add_argument('--concurrency', type=int, required=True, help='sessions running at the same time')
    parser.add_argument('--json', action='store_true', help='print JSON')
    args = parser.parse_args(argv)
    if min(args.runs, args.conditions, args.concurrency) < 1:
        parser.error('--runs, --conditions and --concurrency must be at least 1')
    if not all(math.isfinite(v) and v > 0 for v in (args.max_run_usd, args.timeout)):
        parser.error('--max-run-usd and --timeout must be positive')
    result = estimate(args.runs, args.conditions, args.max_run_usd, args.timeout, args.concurrency)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"{result['runs_total']} runs ({args.runs} per condition x {args.conditions} conditions)")
    print(f"worst-case spend: USD {result['worst_case_usd']:.2f} (pass --budget-usd {result['worst_case_usd']:g})")
    print(f"worst-case time, one at a time: {result['serial_hours']:g} h")
    print(f"worst-case time, {args.concurrency} at a time: {result['concurrent_hours']:g} h")
    print(result['definition'])
    for caveat in result['caveats']:
        print('caveat: ' + caveat)
    return 0


if __name__ == '__main__':
    sys.exit(main())
