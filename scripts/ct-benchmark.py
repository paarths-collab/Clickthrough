#!/usr/bin/env python3
"""Summarize repeated, comparable benchmark cohorts without mixing revisions or conditions.

A cohort is one project, product commit, harness, model and audit index, and
for the conditions with a pack one pack revision (a blank revision is
"unknown" and never comparable). First audits (audit_index 1, or blank in old
rows) and repeat audits (2+) are summarized separately and never pooled
together.

Conditions, and the arm each one is in the design (docs/clickthrough-bench.md):
baseline is A (no pack); pack is B (the pack installed fresh, nothing carried;
repeat audits only); skills is B on a first audit and C on a repeat audit (the
pack plus the state carried from the previous audit). C is never pooled with,
or reported as, B.

The comparison of a cohort (comparison_ready, difference_skills_minus_baseline)
is skills against baseline, as before. A repeat cohort with pack runs also
gets comparisons pack - baseline (B - A, the pack's procedure) and skills -
pack (C - B, what carried state adds). A comparison needs at least three clean
runs of each side (docs/benchmark-integrity.md, section 3), the same recorded
budget, for repeat audits the same prior report, and rows scored the same way
(known_change_set).

--exclusions takes the saved output of `audit-run.py <cohort> --json` (repeat
it for several cohorts). A run the audit did not mark clean is excluded: it is
listed with its verdict and evidence, and left out of every median, total and
comparison. --resolutions takes the list a person wrote for the audit's
unknown runs, one line each, `<run_id> clean|excluded <reason>`; only an
unknown run can be resolved as clean. When the audit found the cohort itself
not comparable (stopped early, not interleaved, unequal settings), every
cohort holding its runs is not comparison-ready.

Every metric is reported on its own, per condition, as the median and as the
value of every run (per_run); none is ever combined with another: confirmed
issues, recall, precision, wrong READY verdicts, tokens, minutes and dollars
(cost_usd) and each per confirmed issue, reproduced findings, seconds to the
first confirmed finding, unnecessary tests and reviewer minutes. A blank value
is unknown: it is left out of medians and makes a total unknown (null), never
zero. Repeat-audit cohorts that are
comparison-ready and whose scored change sets are held-out (per the project's
change-set answer key, found through experiment/projects/) are totalled per
project, harness, model and pack revision; dev sets are reported with
measurement false and never pooled. Rows that contradict themselves exit 2.

Langfuse (docs/benchmark-langfuse.md): a run counts only when Langfuse holds it
as stored. --langfuse COHORT (repeatable) reads each run's langfuse.json, the
ledger experiment/langfuse-store.py writes; a row counts only when its trace,
its audit verdict and its scores were all read back from Langfuse (status
verified) and every score Langfuse holds equals the row's value. Every other
row is excluded with verdict not-in-langfuse and the reason, like an audit
exclusion. Without --langfuse nothing is confirmed: the output starts with
{"audit": "langfuse", "checked": false}, every row is excluded and no cohort
is comparison-ready ("no Langfuse confirmation given"). Nothing turns this
off. Rows of a rehearsal (mode rehearsal) are always excluded, verdict
rehearsal: they are not benchmark runs.
"""
import argparse
import csv
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from statistics import median

EXPERIMENT = Path(__file__).resolve().parent.parent / 'experiment'
PROJECTS = EXPERIMENT / 'projects'
KEY = ('project', 'commit', 'harness', 'model', 'audit_index')
CONDITIONS = ('baseline', 'pack', 'skills')
PAIR = ('baseline', 'skills')  # the comparison every cohort has always reported
PACKED = ('pack', 'skills')
EXTRA_PAIRS = (('pack', 'baseline', 'B - A: the pack procedure, nothing carried'),
               ('skills', 'pack', 'C - B: what the carried state adds'))
MEDIANS = ('minutes', 'tokens', 'cost_usd', 'false_alarms', 'found_with_evidence', 'human_help',
           'reproduced_findings', 'seconds_to_first_finding', 'unnecessary_tests', 'review_minutes')
TOTALS = ('truth_total', 'found', 'missed', 'extra_real', 'false_alarms', 'human_help', 'minutes', 'tokens')
# Totals that are unknown (null) when any run left them blank, rather than counting a blank as zero.
KNOWN_TOTALS = ('cost_usd', 'reproduced_findings', 'unnecessary_tests', 'review_minutes')
INTEGRITY = ('integrity_total', 'integrity_failures')
# The scores langfuse-store.py sends, one per metric (never combined), named ct.<name> in Langfuse.
SCORE_NUMBERS = ('found', 'truth_total', 'missed', 'extra_real', 'false_alarms', 'found_with_evidence',
                 'reproduced_findings', 'seconds_to_first_finding', 'unnecessary_tests', 'review_minutes',
                 'cost_usd', 'minutes')
NO_LANGFUSE = 'no Langfuse confirmation given'
UNCHECKED = object()  # summarize(langfuse=UNCHECKED): no ledger was given, so no row counts
MIN_RUNS = 3
SET_ROW = re.compile(r'^\|\s*`([^`]+)`\s*\|\s*(dev|held-out)\s*\|\s*([A-Za-z-]+)', re.M)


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


def text(row, column):
    return (row.get(column) or '').strip()


def pack_revision(row):
    """The pack revision a run with the pack used; '' when not recorded (baseline runs have none)."""
    value = text(row, 'pack_revision')
    return '' if value.lower() == 'unknown' else value


def arm(condition, repeat):
    """A, B or C: skills is B on a first audit (nothing to carry) and C on a repeat audit."""
    return {'baseline': 'A', 'pack': 'B'}.get(condition, 'C' if repeat else 'B')


def parse_sets(text_):
    return {name: {'split': split, 'kind': kind} for name, split, kind in SET_ROW.findall(text_)}


def project_sets():
    """Project id -> change set id -> {split, kind}, from each registered project's change-set key."""
    out = {}
    for path in sorted(PROJECTS.glob('*.json')):
        try:
            entry = json.loads(path.read_text())
            key = entry.get('change_set_key')
            out[entry['id']] = parse_sets((EXPERIMENT / 'answer-key' / key).read_text()) if key else {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def parts(value):
    return [p for p in (value or '').split('+') if p]


def check_rows(rows):
    """Reject rows that contradict themselves; blank numbers stay unknown, not zero."""
    for row in rows:
        run = row.get('run_id') or '?'

        def fail(message):
            raise ScorecardError(f'run {run}: {message}')

        condition = text(row, 'condition')
        if condition not in CONDITIONS:
            fail(f"condition must be baseline, pack or skills (pack only on a repeat audit), not {condition!r}")
        if condition == 'pack' and audit_index(row) == '1':
            fail('condition pack is for repeat audits; on a first audit the pack with nothing carried is skills')
        wrong = text(row, 'wrong_ready').lower()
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
        checks, failures = (number(row, k) for k in INTEGRITY)
        if checks is not None and failures is not None and failures > checks:
            fail(f'integrity_failures ({failures:g}) is more than integrity_total ({checks:g})')
        for column in MEDIANS + ('truth_total', 'found', 'extra_real'):
            value = number(row, column)
            if value is not None and value < 0:
                fail(f'{column} is negative ({value:g})')
        reproduced, extra = number(row, 'reproduced_findings'), number(row, 'extra_real')
        if reproduced is not None and found is not None and reproduced > found + (extra or 0):
            fail(f'reproduced_findings ({reproduced:g}) is more than the confirmed findings '
                 f'(found + extra_real = {found + (extra or 0):g})')
        known, applied = parts(text(row, 'known_change_set')), parts(text(row, 'change_set'))
        if known and (len(known) >= len(applied) or applied[:len(known)] != known):
            fail(f"known_change_set {'+'.join(known)!r} must be the change sets before the last of "
                 f"change_set {'+'.join(applied)!r}")


def run_metrics(row):
    """Per-run numbers; None where the row does not say."""
    out = {k: number(row, k) for k in MEDIANS}
    truth, found = number(row, 'truth_total'), number(row, 'found')
    extra, alarms = number(row, 'extra_real') or 0, number(row, 'false_alarms') or 0
    out['recall'] = found / truth if truth and found is not None else None
    confirmed = (found or 0) + extra
    out['precision'] = confirmed / (confirmed + alarms) if confirmed + alarms else None
    out['wrong_ready'] = int(text(row, 'wrong_ready').lower() == 'yes')
    out['confirmed_issues'] = confirmed
    for kind in ('tokens', 'minutes', 'cost_usd'):
        out[f'{kind}_per_confirmed_issue'] = out[kind] / confirmed if confirmed and out[kind] is not None else None
    return out


def score_values(row):
    """{name: (data type, value)} of every metric this row knows; a blank value is left out, never 0."""
    out = {}
    for column in SCORE_NUMBERS:
        value = number(row, column)
        if value is not None:
            out[column] = ('NUMERIC', value)
    tokens = number(row, 'tokens')
    if tokens is not None:
        out['tokens_total'] = ('NUMERIC', tokens)
    metrics = run_metrics(row)
    for name in ('recall', 'precision'):
        if metrics[name] is not None:
            out[name] = ('NUMERIC', metrics[name])
    wrong = text(row, 'wrong_ready').lower()
    if wrong in ('yes', 'no'):
        out['wrong_ready'] = ('BOOLEAN', 1 if wrong == 'yes' else 0)
    if text(row, 'verdict'):
        out['verdict'] = ('CATEGORICAL', text(row, 'verdict'))
    return out


def same_value(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)))
    return a == b


def load_ledgers(cohorts):
    """{run_id: ledger} from runs/*/langfuse.json of each cohort folder written by run-cohort.py."""
    ledgers = {}
    for cohort in cohorts:
        runs = Path(cohort) / 'runs'
        if not runs.is_dir():
            raise ScorecardError(f'{cohort} has no runs/ folder; give a cohort folder written by run-cohort.py')
        for folder in sorted(p for p in runs.iterdir() if p.is_dir()):
            try:
                run = json.loads((folder / 'run.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            path = folder / 'langfuse.json'
            try:
                ledger = json.loads(path.read_text(encoding='utf-8'))
            except OSError:
                ledger = {}
            except ValueError:
                raise ScorecardError(f'{path} is not JSON')
            if isinstance(run, dict) and run.get('run_id'):
                ledgers[run['run_id']] = dict(ledger if isinstance(ledger, dict) else {}, _source=str(path))
    return ledgers


def langfuse_reason(row, ledger):
    """Why a row does not count as stored in Langfuse; None when it does."""
    if ledger is None or not ledger.get('trace_id'):
        return 'no Langfuse ledger (langfuse.json) for this run'
    for part, block in (('trace', ledger), ('audit', ledger.get('audit') or {}), ('scores', ledger.get('scores') or {})):
        status = block.get('status') if isinstance(block, dict) else None
        if status != 'verified':
            return f'{part} {status or "not sent"} in Langfuse'
    held = (ledger.get('scores') or {}).get('values') or {}
    wanted = {f'ct.{name}': value for name, (_, value) in score_values(row).items()}
    for name in sorted(set(held) | set(wanted)):
        if name not in wanted:
            return f'Langfuse holds {name} but the row leaves it blank'
        if name not in held:
            return f'Langfuse does not hold {name}'
        if not same_value(held[name], wanted[name]):
            return f'{name} in Langfuse differs from the row'
    return None


def summarize_condition(rows, repeat, condition):
    runs = [run_metrics(r) for r in rows]
    medians = {}
    for metric in runs[0]:
        values = [r[metric] for r in runs if r[metric] is not None]
        if values:
            medians[metric] = median(values)
    # Every run's value, in scorecard order, so no metric is only ever seen as a median.
    per_run = {'run_id': [text(r, 'run_id') for r in rows], **{m: [r[m] for r in runs] for m in runs[0]}}
    summary = {'arm': arm(condition, repeat), 'runs': len(rows), 'median': medians, 'per_run': per_run,
               'runs_without_confirmed_issue': sum(1 for r in runs if not r['confirmed_issues'])}
    if repeat:
        summary['totals'] = totals(rows)
    return summary


def totals(rows):
    sums = {k: sum(number(r, k) or 0 for r in rows) for k in TOTALS}
    caught = sums['found']
    out = {
        'runs': len(rows),
        'regressions_planted': sums['truth_total'],
        'regressions_caught': caught,
        'regressions_missed': sums['truth_total'] - caught,
        'extra_real': sums['extra_real'],
        'false_alarms': sums['false_alarms'],
        'wrong_verdicts': sum(int(text(r, 'wrong_ready').lower() == 'yes') for r in rows),
        'human_help': sums['human_help'],
        'minutes': sums['minutes'],
        'tokens': sums['tokens'],
        'tokens_per_confirmed_issue': sums['tokens'] / (caught + sums['extra_real']) if caught + sums['extra_real'] else None,
        'minutes_per_confirmed_issue': sums['minutes'] / (caught + sums['extra_real']) if caught + sums['extra_real'] else None,
    }
    for column in KNOWN_TOTALS:
        values = [number(r, column) for r in rows]
        out[column] = sum(values) if rows and None not in values else None
    confirmed = caught + sums['extra_real']
    out['cost_usd_per_confirmed_issue'] = out['cost_usd'] / confirmed if confirmed and out['cost_usd'] is not None else None
    # Integrity checks only exist on some change-set kinds; rows without them stay out of the count.
    scored = [r for r in rows if number(r, 'integrity_total') is not None]
    out['integrity_checks'] = sum(number(r, 'integrity_total') for r in scored) if scored else None
    out['integrity_failures'] = sum(number(r, 'integrity_failures') or 0 for r in scored) if scored else None
    return out


def limitations(conditions, repeat, revision, pair=PAIR, excluded=(), audit_problems=None):
    """Why the pair of conditions in this cohort cannot be compared; [] when it can.

    conditions holds the runs kept after exclusions; excluded the rows the audit excluded; audit_problems
    maps a run_id to the problems its audit found with the whole cohort."""
    problems = []
    first, second = pair
    if any(len(conditions.get(c, [])) < MIN_RUNS for c in pair):
        dropped = [r for r in excluded if text(r, 'condition') in pair]
        problems.append(f'Need at least {MIN_RUNS} runs per condition ({first} and {second}) on the same product '
                        'commit, harness, model and audit index'
                        + (f', counting only clean runs ({len(dropped)} excluded by the audit)' if dropped else '')
                        + '.')
    found = []
    for row in [r for c in pair for r in conditions.get(c, [])] + [r for r in excluded if text(r, 'condition') in pair]:
        found += [p for p in (audit_problems or {}).get(text(row, 'run_id'), []) if p not in found]
    if found:
        problems.append('audit-run.py found the cohort not comparable: ' + '; '.join(found) + '.')
    for name in pair:
        if name in PACKED and conditions.get(name) and not revision:
            problems.append(f'{name.capitalize()} runs have no recorded pack revision (pack revision unknown); '
                            'they cannot be compared or pooled.')
    rows = [r for c in pair for r in conditions.get(c, [])]
    budgets = {text(r, 'budget') for r in rows}
    if len(budgets) > 1:
        problems.append(f"Runs had different budgets ({', '.join(sorted(b or 'blank' for b in budgets))}); "
                        'conditions are only comparable under the same budget.')
    elif repeat and rows and budgets == {''}:
        problems.append('Repeat-audit runs have no recorded budget; conditions are only comparable under the same recorded budget.')
    if repeat:
        priors = {text(r, 'prior_run') for r in rows}
        if len(priors) > 1:
            problems.append(f"Runs had different prior reports ({', '.join(sorted(p or 'blank' for p in priors))}); "
                            'both conditions must get the same prior report.')
        elif rows and priors == {''}:
            problems.append('Repeat-audit runs name no prior report (prior_run); both conditions must get the same prior report.')
        known = {text(r, 'known_change_set') for r in rows}
        if len(known) > 1:
            problems.append(f"Runs were scored against different parts of the change set (known_change_set "
                            f"{', '.join(sorted(k or 'blank' for k in known))}); score every run the same way.")
    change_sets = {text(r, 'change_set') for r in rows}
    if len(change_sets) > 1:
        problems.append('Rows with the same commit name different change sets; fix the scorecard.')
    return problems


def scored_split(project, row, sets_of):
    """(split, kinds) of the change sets a repeat row was scored on.

    Without known_change_set every set is scored, and only a single set has a split (stacked sets
    scored together were never measurement). With it, the scored sets are the ones after it, and
    they are held-out only when every one of them is."""
    sets = sets_of(project)
    applied, known = parts(text(row, 'change_set')), parts(text(row, 'known_change_set'))
    scored = applied[len(known):]
    kinds = [sets.get(s, {}).get('kind', 'unknown') for s in scored]
    if not known:
        joined = '+'.join(applied)
        return sets.get(joined, {}).get('split', 'unknown'), kinds
    found = {sets.get(s, {}).get('split', 'unknown') for s in scored}
    return (found.pop() if len(found) == 1 else 'unknown'), kinds


def summarize(rows, split_of=None, exclusions=None, langfuse=None):
    """The cohort summaries. exclusions is what load_exclusions returns, or None. langfuse is what
    load_ledgers returns, or UNCHECKED when no ledger was given (then no row counts); None leaves the
    Langfuse rule out, for callers that only test the comparison rules. Rehearsal rows never count."""
    check_rows(rows)
    excluded_ids, audit_problems = exclusions or ({}, {})
    excluded_ids = dict(excluded_ids)
    for row in rows:
        run_id = text(row, 'run_id')
        if text(row, 'mode') == 'rehearsal':
            excluded_ids[run_id] = {'verdict': 'rehearsal', 'reason': 'a rehearsal, not a benchmark run'}
        elif langfuse is UNCHECKED:
            excluded_ids.setdefault(run_id, {'verdict': 'not-in-langfuse', 'reason': NO_LANGFUSE})
        elif langfuse is not None:
            reason = langfuse_reason(row, langfuse.get(run_id))
            if reason:
                entry = {'verdict': 'not-in-langfuse', 'reason': reason,
                         'source': (langfuse.get(run_id) or {}).get('_source', '')}
                if run_id in excluded_ids:
                    excluded_ids[run_id] = dict(excluded_ids[run_id], langfuse=reason)
                else:
                    excluded_ids[run_id] = entry
    if split_of is None:
        registry = project_sets()

        def sets_of(project):
            return registry.get(project, {})
    else:
        # A flat {change set: split} map, as older callers pass, applies to every project.
        flat = {name: {'split': split, 'kind': 'unknown'} for name, split in split_of.items()}

        def sets_of(project):
            return flat
    groups = defaultdict(lambda: defaultdict(list))
    dropped = defaultdict(list)
    for row in rows:
        key = tuple(audit_index(row) if k == 'audit_index' else text(row, k) for k in KEY)
        if text(row, 'run_id') in excluded_ids:
            dropped[key].append(row)
            groups[key]  # a cohort whose every run was excluded is still listed
        else:
            groups[key][text(row, 'condition')].append(row)
    cohorts = []
    for key, by_condition in groups.items():
        # Runs with a pack of different revisions are different cohorts; baseline runs have no pack
        # and sit in each of them.
        revisions = sorted({pack_revision(r) for c in PACKED for r in by_condition.get(c, [])}) or ['']
        for revision in revisions:
            conditions = {name: [r for r in rs if name not in PACKED or pack_revision(r) == revision]
                          for name, rs in by_condition.items()}
            conditions = {name: rs for name, rs in conditions.items() if rs}
            gone = [r for r in dropped[key] if text(r, 'condition') not in PACKED or pack_revision(r) == revision]
            cohorts.append((key + (revision,), conditions, gone))
    summaries = []
    for key, conditions, gone in sorted(cohorts, key=lambda item: (item[0][4] != '1', item[0])):
        repeat = key[4] != '1'
        cohort = dict(zip(KEY, key))
        cohort['pack_revision'] = key[5] or 'unknown'
        first = next(r for rs in list(conditions.values()) + [gone] for r in rs)
        cohort['change_set'] = text(first, 'change_set')
        if text(first, 'known_change_set'):
            cohort['known_change_set'] = text(first, 'known_change_set')
        summary = {'audit': 'repeat' if repeat else 'first', 'cohort': cohort,
                   'conditions': {name: summarize_condition(rs, repeat, name) for name, rs in sorted(conditions.items())}}
        if gone:
            summary['excluded_runs'] = [dict(excluded_ids[text(r, 'run_id')], run_id=text(r, 'run_id'),
                                             condition=text(r, 'condition')) for r in gone]
        if repeat:
            split, kinds = scored_split(cohort['project'], first, sets_of)
            summary['change_set_split'] = split
            summary['change_set_kinds'] = kinds
            summary['measurement'] = split == 'held-out'
        problems = limitations(conditions, repeat, key[5], excluded=gone, audit_problems=audit_problems)
        if langfuse is UNCHECKED:
            problems.append(f'{NO_LANGFUSE}: no run counts until Langfuse holds it (--langfuse).')
        summary['comparison_ready'] = not problems
        if problems:
            summary['limitation'] = ' '.join(problems)
        else:
            summary['difference_skills_minus_baseline'] = difference(summary, 'skills', 'baseline')
        if repeat and 'pack' in conditions:
            summary['comparisons'] = {}
            for later, earlier, meaning in EXTRA_PAIRS:
                found = limitations(conditions, repeat, key[5], pair=(earlier, later), excluded=gone,
                                    audit_problems=audit_problems)
                if langfuse is UNCHECKED:
                    found.append(f'{NO_LANGFUSE}.')
                entry = {'arms': meaning, 'ready': not found}
                if found:
                    entry['limitation'] = ' '.join(found)
                else:
                    entry['difference'] = difference(summary, later, earlier)
                summary['comparisons'][f'{later}_minus_{earlier}'] = entry
        summary['_rows'] = conditions
        summaries.append(summary)
    output = [{k: v for k, v in c.items() if k != '_rows'} for c in summaries]
    output.extend(pooled_repeats(summaries))
    if exclusions is not None or excluded_ids:
        # Every run the audit excluded, scored or not: excluded runs are published, never dropped.
        output.insert(0, {'audit': 'exclusions',
                          'excluded': [dict(v, run_id=k) for k, v in sorted(excluded_ids.items())]})
    if langfuse is not None:
        counted = sum(1 for r in rows if text(r, 'run_id') not in excluded_ids)
        output.insert(0, {'audit': 'langfuse', 'checked': langfuse is not UNCHECKED, 'rows': len(rows),
                          'rows_counted': counted,
                          **({'limitation': NO_LANGFUSE} if langfuse is UNCHECKED else {})})
    return output


def difference(summary, later, earlier):
    a, b = (summary['conditions'][c]['median'] for c in (later, earlier))
    return {k: a[k] - b[k] for k in sorted(set(a) & set(b)) if k != 'arm'}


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
            pool['conditions'] = pooled_totals(ready, PAIR)
        elif not measured:
            pool['limitation'] = 'No held-out change set in this pool; dev and unlisted change sets are reported but never pooled.'
        else:
            pool['limitation'] = 'No repeat-audit cohort has enough comparable runs to total.'
        extra = {}
        for later, earlier, meaning in EXTRA_PAIRS:
            name = f'{later}_minus_{earlier}'
            fit = [c for c in measured if c.get('comparisons', {}).get(name, {}).get('ready')]
            if fit:
                extra[name] = {'arms': meaning, 'cohorts_ready': len(fit),
                               'conditions': pooled_totals(fit, (earlier, later))}
        if extra:
            pool['comparisons'] = extra
        out.append(pool)
    return out


def pooled_totals(cohorts, pair):
    # Baseline rows are shared by the cohorts of one commit; count each run once.
    result = {}
    for name in pair:
        result[name] = totals(list({id(r): r for c in cohorts for r in c['_rows'].get(name, [])}.values()))
        result[name]['arm'] = arm(name, True)
    return result


def load_exclusions(audits, resolutions=None):
    """({run_id: {verdict, reason}}, {run_id: [cohort problems]}) from saved audit-run.py --json output.

    A run that is not clean is excluded with its evidence as the reason, unless a resolution line
    names it clean, which is allowed only for an unknown run. A cohort the audit found not comparable
    for a reason other than the clean-run count (which this summary recounts) gives every run of it
    those problems."""
    excluded, problems, verdicts = {}, {}, {}
    for path in audits:
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ScorecardError(f'cannot read the audit output {path}: {error}')
        if not isinstance(data, dict) or not isinstance(data.get('runs'), list):
            raise ScorecardError(f'{path} is not the --json output of audit-run.py')
        cohort = data.get('problems_before_exclusions', data.get('cohort_problems')) or []
        for run in data['runs']:
            run_id = run.get('run_id') if isinstance(run, dict) else None
            if not run_id:
                raise ScorecardError(f"{path}: run {run.get('run') if isinstance(run, dict) else run!r} has no "
                                     'run_id; audit it again with this version of audit-run.py')
            verdicts[run_id] = run.get('verdict')
            if data.get('comparable') is False and cohort:
                problems[run_id] = list(cohort)
            if run.get('verdict') != 'clean':
                reasons = '; '.join(f"{e.get('check')} {e.get('where')}: {e.get('detail')}"
                                    for e in run.get('evidence') or [] if e.get('verdict') == run.get('verdict'))
                excluded[run_id] = {'verdict': run.get('verdict'), 'reason': reasons or 'no evidence recorded',
                                    'source': str(path)}
    for line in (Path(resolutions).read_text(encoding='utf-8').splitlines() if resolutions else []):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        fields = line.split(None, 2)
        if len(fields) < 3 or fields[1] not in ('clean', 'excluded'):
            raise ScorecardError(f'resolution line {line!r}: write <run_id> clean|excluded <reason>')
        run_id, decision, reason = fields
        if run_id not in verdicts:
            raise ScorecardError(f'resolution for {run_id}: no audit given lists that run')
        if decision == 'clean':
            if verdicts[run_id] != 'unknown':
                raise ScorecardError(f'resolution for {run_id}: only an unknown run can be resolved as clean, '
                                     f'and this one is {verdicts[run_id]}')
            excluded.pop(run_id, None)
        else:
            excluded[run_id] = dict(excluded.get(run_id, {'verdict': verdicts[run_id], 'source': resolutions}),
                                    resolution=reason)
    return excluded, problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('scorecard')
    parser.add_argument('--exclusions', action='append', default=[], metavar='AUDIT.json',
                        help='saved output of audit-run.py --json; runs it did not mark clean are excluded')
    parser.add_argument('--resolutions', help='resolutions of unknown runs: lines <run_id> clean|excluded <reason>')
    parser.add_argument('--langfuse', action='append', default=[], metavar='COHORT',
                        help='cohort folder whose runs/*/langfuse.json say what Langfuse holds; a row counts only '
                        'when its run is verified there (repeat for several cohorts)')
    args = parser.parse_args()
    if args.resolutions and not args.exclusions:
        parser.error('--resolutions needs the --exclusions it resolves')
    with open(args.scorecard, newline='') as stream:
        rows = list(csv.DictReader(stream))
    try:
        exclusions = load_exclusions(args.exclusions, args.resolutions) if args.exclusions else None
        ledgers = load_ledgers(args.langfuse) if args.langfuse else UNCHECKED
        output = summarize(rows, exclusions=exclusions, langfuse=ledgers)
    except ScorecardError as error:
        print(f'ct-benchmark: {error}', file=sys.stderr)
        return 2
    print(json.dumps(output, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
