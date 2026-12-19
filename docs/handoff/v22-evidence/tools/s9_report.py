"""Stage-9 tables (BENCHMARKS-final.md body). Usage: python3 s9_report.py bench-stage9.json [bench-stage7.json]"""
import json
import statistics
import sys

d = json.load(open(sys.argv[1]))
d = d.get('local_benchmark', d)
P = json.load(open(sys.argv[2]))['local_benchmark'] if len(sys.argv) > 2 else None
L = []


def w(line=''):
    L.append(line)


def sv(a, b):
    if a in (None, 0) or b is None:
        return 'n/a'
    return '%.0f%%' % (100.0 * (a - b) / a)


def row(name, a, b, unit='', note=''):
    diff = None if a is None or b is None else b - a
    fa = lambda x: 'n/a' if x is None else (('%g' % x) if isinstance(x, float) else '{:,}'.format(x))
    w('| %s | %s | %s | %s | %s | %s |' % (name, fa(a) + unit, fa(b) + unit, ('%+g' % diff if isinstance(diff, float)
      else ('{:+,}'.format(diff) if diff is not None else 'n/a')) + (unit if diff is not None else ''), sv(a, b), note))


NM = 'not measured (needs live cohort)'
hard = d['S1']['sample-app-hard']
w('### B. What an agent must read (estimated tokens = characters/4), A = afe28aa, B = this branch')
w()
w('Context-pack tokens exclude the per-session overhead (MCP tools/list + the scenario\'s skill), shown separately '
  'below. "Saving" = 100 x (A - B) / A; negative means B reads more.')
w()
w('| Scenario (sample-app-hard unless noted) | A (before) | B (after) | Difference | Saving | Note |')
w('|---|---|---|---|---|---|')
for app in ('sample-app', 'sample-app-hard'):
    r = d['S1'][app]
    row('S1 first discovery (%s)' % app, r['A']['tokens_est'], r['B']['tokens_est'], '', 'skill asks the graph only on re-discovery')
    if 'B_with_overview' in r:
        row('S1 first discovery (%s), B also reads an overview (stage-7 method)' % app, r['A']['tokens_est'], r['B_with_overview']['tokens_est'], '', 'variant')
for app in ('sample-app', 'sample-app-hard'):
    r = d['S2'][app]
    row('S2 repeat, no change (%s), A via git' % app, r['A']['tokens_est'], r['B']['tokens_est'])
    row('S2 repeat, no change (%s), A rescans' % app, r['A_rescan']['tokens_est'], r['B']['tokens_est'], '',
        'upper bound for A')
cs = d['change_sets']
for name, label in (('signup-form-tidy', 'S3 small localised change'), ('ticket-lookup-helper', 'S4 shared dependency'),
                    ('new-feature-feedback', 'S5 new feature'), ('rename-contact-page', 'S6 renamed/deleted feature')):
    r = cs[name]
    row('%s (%s)' % (label, name), r['A']['tokens_est'], r['B']['tokens_est'], '', 'diff counted in both')
held = [n for n, r in cs.items() if r.get('split') == 'held-out']
allsets = [n for n, r in cs.items() if r.get('split')]
row('Affected-flow analysis, median over %d held-out sets' % len(held),
    int(statistics.median(cs[n]['A']['tokens_est'] for n in held)),
    int(statistics.median(cs[n]['B']['tokens_est'] for n in held)), '', 'but see recall in C')
row('Affected-flow analysis, median over all 8 sets', int(statistics.median(cs[n]['A']['tokens_est'] for n in allsets)),
    int(statistics.median(cs[n]['B']['tokens_est'] for n in allsets)))
if 'S10' in d:
    row('S10 regression check (checkout fixture)', d['S10']['A']['tokens_est'], d['S10']['B']['tokens_est'])
if 'S11' in d:
    row('S11 roles (reply flows)', d['S11']['A']['tokens_est'], d['S11']['B']['tokens_est'], '', 'B: personas + api by_role')
if 'S9_like_resume' in d:
    row('Session restoration (resume vs ct.py status + ct-history), receipts fixture', d['S9_like_resume']['A']['tokens_est'],
        d['S9_like_resume']['B']['tokens_est'], '', 'mechanical analogue of S9')
if 'diagnosis' in d:
    row('Failure diagnosis, owner example F4 (receipt files vs ask diagnose)', d['diagnosis']['A_pack_F4']['tokens_est'],
        d['diagnosis']['B_pack_F4']['tokens_est'])
row('S14 full cycle (composite of the parts above)', d['S14_full_cycle']['A_tokens_est'], d['S14_full_cycle']['B_tokens_est'],
    '', 'composite estimate')
o = d['session_overhead']['sample-app-hard']
row('Per-session overhead: MCP tools/list', o['A']['tools_list']['tokens_est'], o['B']['tools_list']['tokens_est'], '',
    '%d vs %d tools' % (o['A']['tools_list']['tools'], o['B']['tools_list']['tools']))
row('Per-session overhead: all installed SKILL.md files', -(-o['A']['skills_bytes'] // 4), -(-o['B']['skills_bytes'] // 4))
w()
w('Provider-reported figures:')
w()
w('| Measure | A | B | Difference | Saving |')
w('|---|---|---|---|---|')
for m in ('uncached input tokens', 'output tokens', 'cache creation tokens', 'cache read tokens', 'wall-clock per task',
          'active agent time', 'tool calls', 'files read by the agent', 'model calls', 'cost (USD)'):
    w('| %s | %s | %s | | |' % (m, NM, NM))
w()
w('Mechanical time (p50 of %d runs, fresh process, monotonic clock):' % d['runs'])
w()
w('| Step | A | B | Difference | Saving | Note |')
w('|---|---|---|---|---|---|')
for app in ('sample-app', 'sample-app-hard'):
    r = d['S1'][app]
    row('S1 discovery tools (%s), s' % app, r['mechanical_s_p50']['A'], r['mechanical_s_p50']['B'], '',
        'B = inventory + cold graph build')
    r = d['S2'][app]
    row('S2 repeat (%s): inventory again vs graph build unchanged, s' % app, r['mechanical_s_p50']['A'], r['mechanical_s_p50']['B'])
for name in ('signup-form-tidy', 'ticket-lookup-helper'):
    r = cs[name]
    row('%s: ct-affected vs ask impact (read-only), s' % name, r['A_ct_affected']['time']['p50_s'],
        r['B_ask_impact']['time']['p50_s'], '', 'B update+answer once: %ss' % r['B_ask_impact']['update_and_answer_s'])
if 'S10' in d:
    row('S10 ct-history vs ask diagnose, s', d['S10']['A_tools']['p50_s'], d['S10']['B_tools']['p50_s'])
w()
w('### Scale (generated app; B only unless noted; p50/p95 seconds)')
w()
w('| routes | nodes / edges | A inventory | B build cold | B unchanged | B one file changed (files re-analysed) | B ask overview | B ask impact (1 file) | graph folder | peak RSS (build) |')
w('|---|---|---|---|---|---|---|---|---|---|')
for routes, r in sorted(d['S13_scale'].items(), key=lambda kv: int(kv[0])):
    t = lambda x: '%.3f / %.3f' % (x['time']['p50_s'], x['time']['p95_s'])
    w('| %s | %s / %s | %s | %s | %s | %s (%s of %s) | %s | %s | %.1f MB | %.0f MB |' % (
        routes, r['nodes'], r['edges'], t(r['A_inventory']), t(r['B_build_cold']), t(r['B_build_unchanged']),
        t(r['B_build_one_file_changed']), r['B_one_file_stats']['files_analyzed'], r['B_one_file_stats']['files_considered'],
        t(r['B_ask_overview']), t(r['B_ask_impact_one_file']), r['B_graph_dir_bytes'] / 1e6,
        max(r['B_build_cold']['peak_rss_kib'], r['B_build_unchanged']['peak_rss_kib']) / 1024))
w()
w('### C. Quality')
w()
w('Affected flows (sample-app-hard, %d flows). Must = flows whose behaviour the change set changes (hand-mapped '
  'from the answer key probes).' % 79)
w()
w('| change set | split (graph) | must | A selected | A missed | A precision / recall | B selected | B missed | B precision / recall | B ⊇ A |')
w('|---|---|---|---|---|---|---|---|---|---|')
for name, r in sorted(cs.items()):
    if not r.get('split'):
        continue
    a, b = r['A_accuracy'], r['B_accuracy']
    pr = lambda x: '%s / %s' % (x['precision'] if x['precision'] is not None else 'n/a',
                                x['recall'] if x['recall'] is not None else 'n/a')
    w('| %s | %s | %d | %d%s | %s | %s | %d%s | %s | %s | %s |' % (
        name, r['split'], a['must'], a['selected'], ' (run all)' if r['A_ct_affected']['run_all'] else '',
        ', '.join(a['missed']) or '0', pr(a), b['selected'], ' (run all)' if r['B_ask_impact']['run_all'] else '',
        ', '.join(b['missed']) or '0', pr(b), 'yes' if r['B_superset_of_A'] else 'NO'))
tot = lambda k, side: sum(len(cs[n][side]['missed']) for n in cs if cs[n].get('split') == k or (k == 'all' and cs[n].get('split')))
w()
w('Missed must-run flows: A %d (held-out %d), B %d (held-out %d). Unnecessary flows selected: A %d, B %d.' % (
    tot('all', 'A_accuracy'), tot('held-out', 'A_accuracy'), tot('all', 'B_accuracy'), tot('held-out', 'B_accuracy'),
    sum(cs[n]['A_accuracy']['unnecessary'] for n in allsets), sum(cs[n]['B_accuracy']['unnecessary'] for n in allsets)))
for split in ('dev', 'held-out'):
    names = [n for n in allsets if cs[n]['split'] == split]
    for side in ('A_accuracy', 'B_accuracy'):
        sel = sum(cs[n][side]['selected'] for n in names)
        un = sum(cs[n][side]['unnecessary'] for n in names)
        miss = sum(len(cs[n][side]['missed']) for n in names)
        must = sum(cs[n][side]['must'] for n in names)
        w('- %s, %s: selected %d, must %d, missed %d (recall %s), unnecessary %d (pooled precision %s)' % (
            split, side[0], sel, must, miss, round((must - miss) / must, 3) if must else 'n/a', un,
            round((sel - un) / sel, 3) if sel else 'n/a'))
w()
w('| check | result |')
w('|---|---|')
w('| Gate verdict identical A vs B (and with a forged graph) on %d fixtures | %s |' % (
    len(d['gate']), 'yes on all' if all(v['identical'] for v in d['gate'].values()) else 'NO: ' + ', '.join(
        k for k, v in d['gate'].items() if not v['identical'])))
w('| Verdicts seen | %s |' % '; '.join(sorted({'%s: %s' % (k, v['A']['verdict'].split(' (')[0]) for k, v in d['gate'].items()})))
w('| False READY (B READY where A is not) | %d |' % sum(1 for v in d['gate'].values()
                                                      if v['B']['verdict'] == 'READY' and v['A']['verdict'] != 'READY'))
if 'diagnosis' in d:
    w('| Diagnosis class correct (B, checkout fixture, DEV) | %d / %d |' % (d['diagnosis']['B_class_correct'], d['diagnosis']['of']))
    w('| Owner example F4 | %s |' % d['diagnosis']['B_owner_example_F4'])
    w('| Diagnosis (A) | no mechanical diagnosis; needs the live cohort |')
if 'S10' in d:
    w('| Regression F10 visible | A (ct-history pass_to_fail): %s; B (diagnose): %s |' % (
        d['S10']['A_shows_F10_pass_to_fail'], d['S10']['B_says_F10_regressed']))
if 'S12' in d:
    for mode, r in d['S12'].items():
        if mode == 'stale_product':
            w('| Corrupted graph: stale product | proof before %s, after %s |' % (r['proof_before_change'], r['proof']))
        else:
            w('| Corrupted graph: %s | answered %s, same answer as a clean build %s, p50 %.3fs |' % (
                mode, r['answered'], r['answer_equals_clean_build'], r['time']['p50_s']))
w('| S5 new feature found by B | %s |' % cs['new-feature-feedback'].get('B_found'))
w('| S6 renamed feature in B | %s |' % cs['rename-contact-page'].get('B_removed'))
w('| S6 missing in code (flows through the removed page) | %s |' % cs['rename-contact-page'].get('B_missing_in_code'))
w('| Incremental build == full rebuild (S2 both apps, S5, S6) | %s |' % ([d['S2'][a]['B_full_equals_incremental'] for a in d['S2']]
  + [cs['new-feature-feedback']['B_full_equals_incremental'], cs['rename-contact-page']['B_full_equals_incremental']]))
w()
w('Answer size by detail level (B, sample-app-hard, estimated tokens): %s' % d['detail_levels'])

# ---- D. ROI (local estimates only)
o = d['session_overhead']['sample-app-hard']
tl_delta = o['B']['tools_list']['tokens_est'] - o['A']['tools_list']['tokens_est']


def saving_with_overhead(r):
    if r['A'].get('overhead_tokens_est') and r['A']['overhead_tokens_est'] != r['B'].get('overhead_tokens_est'):
        return r['A']['with_overhead_tokens_est'] - r['B']['with_overhead_tokens_est']
    return r['A']['tokens_est'] - r['B']['tokens_est'] - tl_delta


tasks = {'S2 repeat (A via git)': d['S2']['sample-app-hard']}
for n in held:
    tasks['S3/S4 ' + n] = cs[n]
tasks['S5 new feature'] = cs['new-feature-feedback']
tasks['S6 rename'] = cs['rename-contact-page']
if 'S10' in d:
    tasks['S10 regression'] = d['S10']
if 'S11' in d:
    tasks['S11 roles'] = d['S11']
if 'S9_like_resume' in d:
    tasks['resume'] = d['S9_like_resume']
if 'diagnosis' in d:
    tasks['diagnosis F4'] = {'A': d['diagnosis']['A_pack_F4'], 'B': d['diagnosis']['B_pack_F4']}
savings = {k: saving_with_overhead(v) for k, v in tasks.items()}
med = statistics.median(savings.values())
s1 = d['S1']['sample-app-hard']
initial = s1['B']['with_overhead_tokens_est'] - s1['A']['with_overhead_tokens_est']
w()
w('### D. ROI (LOCAL ESTIMATES: tokens an agent would read, characters/4; not provider usage)')
w()
w('Per-task saving including the per-session tools/list difference (+%d tokens for B):' % tl_delta)
w()
w('| task | A - B (estimated tokens) |')
w('|---|---|')
for k, v in savings.items():
    w('| %s | %+d |' % (k, v))
w()
w('- Initial extra for B at first discovery (S1, sample-app-hard, with overhead): %+d tokens; mechanical time %+.3f s '
  '(graph build).' % (initial, s1['mechanical_s_p50']['B'] - s1['mechanical_s_p50']['A']))
w('- Median saving per comparable task: %d tokens (%d tasks).' % (med, len(savings)))
if med > 0 and initial <= 0:
    w('- No initial extra in what is read: break-even at the first task (the cold build is charged in time below).')
if med > 0:
    if initial > 0:
        w('- Break-even after %.1f tasks (initial extra / median saving).' % (initial / med))
    w('- Cumulative (projection from the median): ' + ', '.join(
        'after %d: %+d' % (n, n * med - initial) for n in (1, 5, 10, 20)) + ' tokens.')
times = []
for n in held:
    times.append(cs[n]['A_ct_affected']['time']['p50_s'] - cs[n]['B_ask_impact']['time']['p50_s'])
per_task = statistics.median(times)
cold_extra = s1['mechanical_s_p50']['B'] - s1['mechanical_s_p50']['A']
if per_task > 0:
    w('- Mechanical time per affected-flow task: B is faster by %.3f s (median of the held-out sets, read-only ask vs '
      'ct-affected); with a cold build extra of %.3f s that breaks even after about %.0f tasks (local; within the '
      'noise of a shared machine). Agent time is not measured.' % (per_task, cold_extra, cold_extra / per_task))
else:
    w('- Mechanical time per affected-flow task: B is slower by %.3f s (median, read-only ask vs ct-affected); with a '
      'cold build extra of %.3f s, B never breaks even on mechanical time. Agent time is not measured.' % (-per_task, cold_extra))
w('- Money: not measured (needs live cohort). Provider-token ROI needs the live cohorts.')
print('\n'.join(L))


# ---- stage 7 -> stage 9 (the optimisations), same methodology
if P:
    L.clear()
    w('### Stage 7 B (56b196b) -> stage 9 B (final), same benchmark (estimated tokens chars/4; times measured p50)')
    w()
    w('| measure | stage 7 B | stage 9 B | Difference | Change |')
    w('|---|---|---|---|---|')

    def r2(name, a, b, unit=''):
        diff = b - a
        fmt = (lambda x: '%.3f' % x) if isinstance(a, float) or isinstance(b, float) else (lambda x: '{:,}'.format(x))
        w('| %s | %s%s | %s%s | %s%s | %s |' % (name, fmt(a), unit, fmt(b), unit, ('%+.3f' % diff) if isinstance(diff, float)
          else '{:+,}'.format(diff), unit, ('%+.0f%%' % (100.0 * diff / a)) if a else 'n/a'))
    po, no = P['session_overhead']['sample-app-hard']['B'], d['session_overhead']['sample-app-hard']['B']
    r2('MCP tools/list (tokens)', po['tools_list']['tokens_est'], no['tools_list']['tokens_est'])
    r2('all SKILL.md files (tokens)', -(-po['skills_bytes'] // 4), -(-no['skills_bytes'] // 4))
    for app in ('sample-app', 'sample-app-hard'):
        r2('S1 first discovery %s, pack (tokens)' % app, P['S1'][app]['B']['tokens_est'], d['S1'][app]['B']['tokens_est'])
        r2('S1 first discovery %s, with overhead (tokens)' % app, P['S1'][app]['B']['with_overhead_tokens_est'],
           d['S1'][app]['B']['with_overhead_tokens_est'])
    r2('S11 roles (tokens)', P['S11']['B']['tokens_est'], d['S11']['B']['tokens_est'])
    r2('S6 rename (tokens; now includes the missing-in-code warnings)', P['change_sets']['rename-contact-page']['B']['tokens_est'],
       d['change_sets']['rename-contact-page']['B']['tokens_est'])
    r2('S14 full cycle composite (tokens)', P['S14_full_cycle']['B_tokens_est'], d['S14_full_cycle']['B_tokens_est'])
    pcs, ncs = P['change_sets'], d['change_sets']
    for split in ('dev', 'held-out'):
        names = [n for n in ncs if ncs[n].get('split') == split]
        r2('unnecessary flows selected, %s sets' % split, sum(pcs[n]['B_accuracy']['unnecessary'] for n in names),
           sum(ncs[n]['B_accuracy']['unnecessary'] for n in names))
        r2('missed must-run flows, %s sets' % split, sum(len(pcs[n]['B_accuracy']['missed']) for n in names),
           sum(len(ncs[n]['B_accuracy']['missed']) for n in names))
    r2('reply-email-setting flows selected', pcs['reply-email-setting']['B_accuracy']['selected'],
       ncs['reply-email-setting']['B_accuracy']['selected'])
    for routes in ('5000', '10000'):
        p, n = P['S13_scale'][routes], d['S13_scale'][routes]
        for key, label in (('B_build_cold', 'cold build'), ('B_build_unchanged', 'unchanged rebuild'),
                           ('B_build_one_file_changed', 'one file changed'), ('B_ask_overview', 'ask overview'),
                           ('B_ask_impact_one_file', 'ask impact (1 file)')):
            r2('%s routes: %s (s)' % (routes, label), p[key]['time']['p50_s'], n[key]['time']['p50_s'])
        r2('%s routes: peak RSS of a build (MB)' % routes,
           round(max(p['B_build_cold']['peak_rss_kib'], p['B_build_unchanged']['peak_rss_kib']) / 1024),
           round(max(n['B_build_cold']['peak_rss_kib'], n['B_build_unchanged']['peak_rss_kib']) / 1024))
        r2('%s routes: graph folder (MB)' % routes, round(p['B_graph_dir_bytes'] / 1e6, 1), round(n['B_graph_dir_bytes'] / 1e6, 1))
    print()
    print('\n'.join(L))
