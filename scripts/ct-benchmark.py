#!/usr/bin/env python3
"""Summarize repeated, comparable baseline/treatment cohorts without mixing revisions.

A cohort is one product commit, harness, model and audit index, and for the
skills condition one pack revision (a blank revision is "unknown" and never
comparable). First audits (audit_index 1, or blank in old rows) and repeat
audits (2+) are summarized separately and never pooled together. A comparison
between conditions is only given for cohorts with at least two runs of each
condition, the same recorded budget and, for repeat audits, the same prior
report. Repeat-audit cohorts that are comparison-ready and use a held-out
change set (per experiment/answer-key/change-sets.md) are also totalled per
project, harness, model and pack revision; dev change sets are reported with
measurement false and never pooled. Rows that contradict themselves exit 2.
"""
import argparse
import csv
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from statistics import median

CHANGE_SETS = Path(__file__).resolve().parent.parent / 'experiment/answer-key/change-sets.md'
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


def pack_revision(row):
    """The pack revision a skills run used; '' when not recorded (baseline runs have none)."""
    value = (row.get('pack_revision') or '').strip()
    return '' if value.lower() == 'unknown' else value


def splits(path=None):
    """Change set id -> 'dev' or 'held-out', read from the answer key; {} when it is not there."""
    try:
        text = (path or CHANGE_SETS).read_text()
    except OSError:
        return {}
    pattern = re.compile(r'^\|\s*`([^`]+)`\s*\|\s*(dev|held-out)\s*\|', re.M)
    return {name: split for name, split in pattern.findall(text)}


def check_rows(rows):
    """Reject rows that contradict themselves; blank numbers stay unknown, not zero."""
    for row in rows:
        run = row.get('run_id') or '?'

        def fail(message):
            raise ScorecardError(f'run {run}: {message}')

        condition = (row.get('condition') or '').strip()
        if condition not in CONDITIONS:
            fail(f"condition must be baseline or skills, not {condition!r}")
        wrong = (row.get('wrong_ready') or '').strip().lower()
        if wrong not in ('yes', 'no'):
            fail(f"wrong_ready must be yes or no, not {row.get('wrong_ready')!r}")
        truth, found, missed = (number(row, k) for k in ('truth_total', 'found', 'missed'))
        evidence = number(row, 'found_with_evidence')
        if truth is not None and found is not None:
            if found > truth:
                fail(f'found ({found:g}) is more than truth_total ({truth:g})')
            if missed is not None and missed != truth - found:
                fail(f'missed ({missed:g}) is not truth_total - found ({truth - found:g})')
        if evidence is not None and found is not None and evidence > found:
            fail(f'found_with_evidence ({evidence:g}) is more than found ({found:g})')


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


def limitations(conditions, repeat, revision):
    problems = []
    if any(len(conditions.get(c, [])) < MIN_RUNS for c in CONDITIONS):
        problems.append(f'Need at least {MIN_RUNS} runs per condition (baseline and skills) on the same product '
                        'commit, harness, model and audit index.')
    if conditions.get('skills') and not revision:
        problems.append('Skills runs have no recorded pack revision (pack revision unknown); '
                        'they cannot be compared or pooled.')
    rows = [r for c in CONDITIONS for r in conditions.get(c, [])]
    budgets = {(r.get('budget') or '').strip() for r in rows}
    if len(budgets) > 1:
        problems.append(f"Runs had different budgets ({', '.join(sorted(b or 'blank' for b in budgets))}); "
                        'conditions are only comparable under the same budget.')
    elif repeat and rows and budgets == {''}:
        problems.append('Repeat-audit runs have no recorded budget; conditions are only comparable under the same recorded budget.')
    if repeat:
        priors = {(r.get('prior_run') or '').strip() for r in rows}
        if len(priors) > 1:
            problems.append(f"Runs had different prior reports ({', '.join(sorted(p or 'blank' for p in priors))}); "
                            'both conditions must get the same prior report.')
        elif rows and priors == {''}:
            problems.append('Repeat-audit runs name no prior report (prior_run); both conditions must get the same prior report.')
    change_sets = {(r.get('change_set') or '').strip() for rows in conditions.values() for r in rows}
    if len(change_sets) > 1:
        problems.append('Rows with the same commit name different change sets; fix the scorecard.')
    return problems


def summarize(rows, split_of=None):
    check_rows(rows)
    split_of = splits() if split_of is None else split_of
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        key = tuple(audit_index(row) if k == 'audit_index' else (row.get(k) or '').strip() for k in KEY)
        groups[key][(row.get('condition') or '').strip()].append(row)
    cohorts = []
    for key, by_condition in groups.items():
        # Skills runs of different pack revisions are different cohorts; baseline runs have no pack
        # and sit in each of them.
        revisions = sorted({pack_revision(r) for r in by_condition.get('skills', [])}) or ['']
        for revision in revisions:
            conditions = {name: [r for r in rs if name != 'skills' or pack_revision(r) == revision]
                          for name, rs in by_condition.items()}
            cohorts.append((key + (revision,), conditions))
    summaries = []
    for key, conditions in sorted(cohorts, key=lambda item: (item[0][4] != '1', item[0])):
        repeat = key[4] != '1'
        cohort = dict(zip(KEY, key))
        cohort['pack_revision'] = key[5] or 'unknown'
        cohort['change_set'] = next(((r.get('change_set') or '').strip() for rs in conditions.values() for r in rs), '')
        summary = {'audit': 'repeat' if repeat else 'first', 'cohort': cohort,
                   'conditions': {name: summarize_condition(rs, repeat) for name, rs in sorted(conditions.items())}}
        if repeat:
            split = split_of.get(cohort['change_set'], 'unknown')
            summary['change_set_split'] = split
            summary['measurement'] = split == 'held-out'
        problems = limitations(conditions, repeat, key[5])
        summary['comparison_ready'] = not problems
        if problems:
            summary['limitation'] = ' '.join(problems)
        else:
            base, skills = (summary['conditions'][c]['median'] for c in CONDITIONS)
            summary['difference_skills_minus_baseline'] = {
                k: skills[k] - base[k] for k in sorted(set(base) & set(skills))}
        summary['_rows'] = conditions
        summaries.append(summary)
    output = [{k: v for k, v in c.items() if k != '_rows'} for c in summaries]
    output.extend(pooled_repeats(summaries))
    return output


def pooled_repeats(cohorts):
    """Repeat-audit totals per project/harness/model/pack revision, from comparison-ready held-out cohorts only."""
    pools = defaultdict(list)
    for cohort in cohorts:
        if cohort['audit'] == 'repeat':
            c = cohort['cohort']
            pools[(c['project'], c['harness'], c['model'], c['pack_revision'])].append(cohort)
    out = []
    for (project, harness, model, revision), members in sorted(pools.items()):
        measured = [c for c in members if c['measurement']]
        ready = [c for c in measured if c['comparison_ready']]
        pool = {'audit': 'repeat', 'pooled': {'project': project, 'harness': harness, 'model': model,
                                              'pack_revision': revision},
                'cohorts_ready': len(ready), 'cohorts_skipped': len(measured) - len(ready),
                'cohorts_not_measurement': len(members) - len(measured),
                'change_sets': sorted({c['cohort']['change_set'] for c in ready}),
                'comparison_ready': bool(ready)}
        if ready:
            # Baseline rows are shared by the cohorts of one commit; count each run once.
            pool['conditions'] = {name: totals(list({id(r): r for c in ready for r in c['_rows'][name]}.values()))
                                  for name in CONDITIONS}
        elif not measured:
            pool['limitation'] = 'No held-out change set in this pool; dev and unlisted change sets are reported but never pooled.'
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
