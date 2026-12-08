#!/usr/bin/env python3
"""Summarize repeated, comparable baseline/treatment cohorts without mixing revisions.

A cohort is one product commit, harness, model and audit index. First audits
(audit_index 1, or blank in old rows) and repeat audits (2+) are summarized
separately and never pooled together. A comparison between conditions is only
given for cohorts with at least two runs of each condition and the same budget.
Repeat-audit cohorts that are comparison-ready are also totalled per project,
harness and model.
"""
import argparse
import csv
from collections import defaultdict
import json
import sys
from statistics import median

KEY = ('project', 'commit', 'harness', 'model', 'audit_index')
CONDITIONS = ('baseline', 'skills')
MEDIANS = ('minutes', 'tokens', 'false_alarms', 'found_with_evidence', 'human_help')
TOTALS = ('truth_total', 'found', 'missed', 'extra_real', 'false_alarms', 'human_help', 'minutes', 'tokens')
MIN_RUNS = 2


class ScorecardError(Exception):
    pass


def number(row, column):
    value = (row.get(column) or '').strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        raise ScorecardError(f"run {row.get('run_id') or '?'}: {column} is not a number: {value!r}")


def audit_index(row):
    return (row.get('audit_index') or '').strip() or '1'


def run_metrics(row):
    """Per-run numbers; None where the row does not say."""
    out = {k: number(row, k) for k in MEDIANS}
    truth, found = number(row, 'truth_total'), number(row, 'found')
    extra, alarms = number(row, 'extra_real') or 0, number(row, 'false_alarms') or 0
    out['recall'] = found / truth if truth and found is not None else None
    confirmed = (found or 0) + extra
    out['precision'] = confirmed / (confirmed + alarms) if confirmed + alarms else None
    out['wrong_ready'] = int((row.get('wrong_ready') or '').strip().lower() == 'yes')
    out['confirmed_issues'] = confirmed
    out['tokens_per_confirmed_issue'] = out['tokens'] / confirmed if confirmed and out['tokens'] is not None else None
    out['minutes_per_confirmed_issue'] = out['minutes'] / confirmed if confirmed and out['minutes'] is not None else None
    return out


def summarize_condition(rows, repeat):
    runs = [run_metrics(r) for r in rows]
    medians = {}
    for metric in runs[0]:
        values = [r[metric] for r in runs if r[metric] is not None]
        if values:
            medians[metric] = median(values)
    summary = {'runs': len(rows), 'median': medians,
               'runs_without_confirmed_issue': sum(1 for r in runs if not r['confirmed_issues'])}
    if repeat:
        summary['totals'] = totals(rows)
    return summary


def totals(rows):
    sums = {k: sum(number(r, k) or 0 for r in rows) for k in TOTALS}
    caught = sums['found']
    return {
        'runs': len(rows),
        'regressions_planted': sums['truth_total'],
        'regressions_caught': caught,
        'regressions_missed': sums['truth_total'] - caught,
        'extra_real': sums['extra_real'],
        'false_alarms': sums['false_alarms'],
        'wrong_verdicts': sum(int((r.get('wrong_ready') or '').strip().lower() == 'yes') for r in rows),
        'human_help': sums['human_help'],
        'minutes': sums['minutes'],
        'tokens': sums['tokens'],
        'tokens_per_confirmed_issue': sums['tokens'] / (caught + sums['extra_real']) if caught + sums['extra_real'] else None,
        'minutes_per_confirmed_issue': sums['minutes'] / (caught + sums['extra_real']) if caught + sums['extra_real'] else None,
    }


def limitations(conditions):
    problems = []
    if any(len(conditions.get(c, [])) < MIN_RUNS for c in CONDITIONS):
        problems.append(f'Need at least {MIN_RUNS} runs per condition (baseline and skills) on the same product '
                        'commit, harness, model and audit index.')
    budgets = {(r.get('budget') or '').strip() for c in CONDITIONS for r in conditions.get(c, [])}
    if len(budgets) > 1:
        problems.append(f"Runs had different budgets ({', '.join(sorted(b or 'blank' for b in budgets))}); "
                        'conditions are only comparable under the same budget.')
    change_sets = {(r.get('change_set') or '').strip() for rows in conditions.values() for r in rows}
    if len(change_sets) > 1:
        problems.append('Rows with the same commit name different change sets; fix the scorecard.')
    return problems


def summarize(rows):
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        key = tuple(audit_index(row) if k == 'audit_index' else (row.get(k) or '').strip() for k in KEY)
        groups[key][(row.get('condition') or '').strip()].append(row)
    cohorts = []
    for key, conditions in sorted(groups.items(), key=lambda item: (item[0][4] != '1', item[0])):
        repeat = key[4] != '1'
        cohort = dict(zip(KEY, key))
        cohort['change_set'] = next(((r.get('change_set') or '').strip() for rs in conditions.values() for r in rs), '')
        summary = {'audit': 'repeat' if repeat else 'first', 'cohort': cohort,
                   'conditions': {name: summarize_condition(rs, repeat) for name, rs in sorted(conditions.items())}}
        problems = limitations(conditions)
        summary['comparison_ready'] = not problems
        if problems:
            summary['limitation'] = ' '.join(problems)
        else:
            base, skills = (summary['conditions'][c]['median'] for c in CONDITIONS)
            summary['difference_skills_minus_baseline'] = {
                k: skills[k] - base[k] for k in sorted(set(base) & set(skills))}
        summary['_rows'] = conditions
        cohorts.append(summary)
    output = [{k: v for k, v in c.items() if k != '_rows'} for c in cohorts]
    output.extend(pooled_repeats(cohorts))
    return output


def pooled_repeats(cohorts):
    """Repeat-audit totals per project/harness/model, from comparison-ready cohorts only."""
    pools = defaultdict(list)
    for cohort in cohorts:
        if cohort['audit'] == 'repeat':
            c = cohort['cohort']
            pools[(c['project'], c['harness'], c['model'])].append(cohort)
    out = []
    for (project, harness, model), members in sorted(pools.items()):
        ready = [c for c in members if c['comparison_ready']]
        pool = {'audit': 'repeat', 'pooled': {'project': project, 'harness': harness, 'model': model},
                'cohorts_ready': len(ready), 'cohorts_skipped': len(members) - len(ready),
                'change_sets': sorted({c['cohort']['change_set'] for c in ready}),
                'comparison_ready': bool(ready)}
        if ready:
            pool['conditions'] = {name: totals([r for c in ready for r in c['_rows'][name]]) for name in CONDITIONS}
        else:
            pool['limitation'] = 'No repeat-audit cohort has enough comparable runs to total.'
        out.append(pool)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('scorecard')
    args = parser.parse_args()
    with open(args.scorecard, newline='') as stream:
        rows = list(csv.DictReader(stream))
    try:
        output = summarize(rows)
    except ScorecardError as error:
        print(f'ct-benchmark: {error}', file=sys.stderr)
        return 2
    print(json.dumps(output, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
