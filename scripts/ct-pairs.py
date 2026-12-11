#!/usr/bin/env python3
"""Choose test combinations from a case card's `dimensions` mapping.

Usage:
    python3 ct-pairs.py CARD.yaml [--all] [--check]

Prints JSON: possible (full product), mode, count, warnings, chosen ({dim: value} each).
Default is a deterministic greedy all-pairs set; --all lists every combination
and refuses above 10,000. See docs/pairwise.md for what pairwise does not cover.
An optional `exclude` list of partial {dim: value} mappings names combinations
that cannot exist: no chosen row matches one, `possible` leaves them out (the
output then adds `excluded`), and --check does not ask for them.
--check also reads each case's optional `values` mapping, compares the card's
selection.possible with the dimensions, lists the pairs (or, with --all, the
combinations) no case covers, adds a `check` key, and exits 1 on any problem.
Needs Python 3 and PyYAML.
"""
import argparse
import itertools
import json
import math
import sys

try:
    import yaml
except ImportError:
    sys.exit("ct-pairs needs PyYAML: pip install pyyaml")

MAX_ALL = 10000


def fail(message):
    sys.exit(f"ct-pairs: error: {message}")


def suspect(value):
    """True for values YAML 1.1 produces from unquoted words: on/off/yes/no/true/false and null/~."""
    return value is None or isinstance(value, bool)


def load_dimensions(path):
    """Return (list of (name, values), warnings, parsed card)."""
    try:
        with open(path, encoding="utf-8") as handle:
            card = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        fail(f"cannot read {path}: {exc}")
    if not isinstance(card, dict) or not card.get("dimensions"):
        fail("missing or empty 'dimensions' mapping")
    dims = card["dimensions"]
    if not isinstance(dims, dict):
        fail("'dimensions' must map each name to a list of values")
    result, warnings, names = [], [], {}
    for name, values in dims.items():
        text = str(name)
        if text in names:
            fail(f"dimension names {names[text]!r} and {name!r} are the same name once written as text ({text!r}); rename one")
        names[text] = name
        if suspect(name):
            warnings.append(f"dimension name {name!r} is not text: YAML reads unquoted on/off/yes/no/true/false/null as "
                            f"booleans or null. Quote the name if you meant the word.")
        if not isinstance(values, list) or not values:
            fail(f"dimension '{name}' has no values")
        seen = set()
        for value in values:
            if isinstance(value, (list, dict)):
                fail(f"dimension '{name}' has a non-scalar value")
            key = (type(value).__name__, value)
            if key in seen:
                fail(f"dimension '{name}' has duplicate value {value!r}")
            seen.add(key)
        if any(suspect(value) for value in values):
            warnings.append(f"dimension '{name}' has boolean or null values {[v for v in values if suspect(v)]!r}: YAML reads "
                            f"unquoted on/off/yes/no/true/false/null as booleans or null. If you meant the words, "
                            f'quote them, e.g. ["on", "off"].')
        result.append((text, values))
    return result, warnings, card


def value_index(dims):
    """{dimension name: (dimension index, {(type name, value): value index})}; type-aware, so true is not "true"."""
    return {name: (d, {(type(v).__name__, v): i for i, v in enumerate(values)})
            for d, (name, values) in enumerate(dims)}


def lookup(index, key, value):
    """(dimension index, value index), or (None, None) / (d, None) when the name or value is unknown."""
    if str(key) not in index:
        return None, None
    d, positions = index[str(key)]
    found = None if isinstance(value, (list, dict)) else positions.get((type(value).__name__, value))
    return d, found


def load_exclusions(card, dims):
    """The card's `exclude` list as [{dimension index: value index}], or None when the card has none."""
    raw = card.get("exclude")
    if raw is None:
        return None
    if not isinstance(raw, list):
        fail("'exclude' must be a list of {dimension: value} mappings")
    index = value_index(dims)
    rules = []
    for n, entry in enumerate(raw, 1):
        if not isinstance(entry, dict) or not entry:
            fail(f"exclude #{n} must be a non-empty {{dimension: value}} mapping")
        rule = {}
        for key, value in entry.items():
            d, found = lookup(index, key, value)
            if d is None:
                fail(f"exclude #{n}: {key} is not a dimension of the card")
            if d in rule:
                fail(f"exclude #{n}: dimension '{key}' is named twice")
            if found is None:
                fail(f"exclude #{n}: {key}={value} is not a value of dimension '{key}'")
            rule[d] = found
        rules.append(rule)
    return rules


def blocked(row, rules):
    """True when the (partial) row, {dimension index: value index}, matches every key of some rule."""
    return any(all(row.get(d) == v for d, v in rule.items()) for rule in rules)


def completable(partial, sizes, rules):
    """True when some full combination extends `partial` without matching a rule."""
    if not rules:
        return True
    row = dict(partial)
    if blocked(row, rules):
        return False
    free = [d for d in range(len(sizes)) if d not in row]

    def extend(pos):
        if pos == len(free):
            return True
        d = free[pos]
        for v in range(sizes[d]):
            row[d] = v
            if not blocked(row, rules) and extend(pos + 1):
                return True
        del row[d]
        return False

    return extend(0)


def valid_rows(sizes, rules):
    """Every full combination no rule matches, as tuples, in itertools.product order."""
    if not rules:
        yield from itertools.product(*(range(s) for s in sizes))
        return
    k, row = len(sizes), {}

    def walk(d):
        if d == k:
            yield tuple(row[c] for c in range(k))
            return
        for v in range(sizes[d]):
            row[d] = v
            if not blocked(row, rules):
                yield from walk(d + 1)
        del row[d]

    yield from walk(0)


def count_excluded(sizes, rules):
    """How many full combinations match at least one rule (inclusion-exclusion; conflicting sets are empty)."""
    total = 0

    def walk(start, merged, sign):
        nonlocal total
        for n in range(start, len(rules)):
            rule = rules[n]
            if any(merged.get(d, v) != v for d, v in rule.items()):
                continue
            joined = {**merged, **rule}
            total += sign * math.prod(s for d, s in enumerate(sizes) if d not in joined)
            walk(n + 1, joined, -sign)

    walk(0, {}, 1)
    return total


def possible_pairs(sizes, rules):
    """Every pair key some allowed full combination contains, in dimension then value order."""
    return [
        pair_key(i, a, j, b)
        for i, j in itertools.combinations(range(len(sizes)), 2)
        for a in range(sizes[i])
        for b in range(sizes[j])
        if completable({i: a, j: b}, sizes, rules)
    ]


def pair_key(dim_a, val_a, dim_b, val_b):
    """Canonical key for one pair of (dimension index, value index)."""
    return (dim_a, val_a, dim_b, val_b) if dim_a < dim_b else (dim_b, val_b, dim_a, val_a)


def pairwise(sizes, rules=()):
    """Greedy all-pairs rows, as tuples of value indexes, one per dimension.

    With `rules`, no row matches a rule, and only pairs some allowed row contains are required.
    """
    k = len(sizes)
    if k == 1:
        return [(v,) for v in range(sizes[0]) if completable({0: v}, sizes, rules)]
    uncovered = set(possible_pairs(sizes, rules))
    rows = []
    while uncovered:
        i, a, j, b = min(uncovered)
        row = [None] * k
        row[i], row[j] = a, b
        for c in range(k):
            if row[c] is not None:
                continue

            def gain(v, c=c):
                return sum(
                    pair_key(d, row[d], c, v) in uncovered
                    for d in range(k)
                    if row[d] is not None
                )

            if rules:
                partial = {d: row[d] for d in range(k) if row[d] is not None}
                candidates = [v for v in range(sizes[c]) if completable({**partial, c: v}, sizes, rules)]
            else:
                candidates = range(sizes[c])
            row[c] = max(candidates, key=gain)
        for p, q in itertools.combinations(range(k), 2):
            uncovered.discard(pair_key(p, row[p], q, row[q]))
        rows.append(tuple(row))
    return rows


def case_coverage(card, dims):
    """Validate every case's `values`. Return (covers, cases_without_values, labels).

    covers has one {dimension index: value index} dict per case that names values;
    labels holds those cases' ids in the same order.
    """
    cases = card.get("cases")
    if cases is None:
        return [], [], []
    if not isinstance(cases, list):
        fail("'cases' must be a list")
    index = value_index(dims)
    covers, without, labels = [], [], []
    for n, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            fail(f"case #{n} is not a mapping")
        label = str(case.get("id", f"#{n}"))
        given = case.get("values")
        if given is not None and not isinstance(given, dict):
            fail(f"case {label}: 'values' must map dimension names to values")
        if not given:
            without.append(label)
            continue
        cover = {}
        for key, value in given.items():
            d, found = lookup(index, key, value)
            if d is None:
                fail(f"case {label}: {key} is not a dimension of the card")
            if found is None:
                fail(f"case {label}: {key}={value} is not a value of dimension '{key}'")
            cover[d] = found
        covers.append(cover)
        labels.append(label)
    return covers, without, labels


def uncovered_units(dims, covers, every, rules=()):
    """Pairs (or full combinations when `every`) no case covers, as {dim: value} mappings.

    Pairs and combinations the `rules` make impossible are not asked for.
    """
    names = [name for name, _ in dims]
    value_lists = [values for _, values in dims]
    sizes = [len(values) for values in value_lists]
    k = len(dims)
    if every:
        seen = {tuple(c[d] for d in range(k)) for c in covers if len(c) == k}
        return [
            {name: values[i] for name, values, i in zip(names, value_lists, row)}
            for row in valid_rows(sizes, rules)
            if row not in seen
        ]
    if k == 1:
        seen = {c[0] for c in covers}
        return [{names[0]: value_lists[0][v]} for v in range(sizes[0])
                if v not in seen and completable({0: v}, sizes, rules)]
    seen = set()
    for c in covers:
        for i, j in itertools.combinations(sorted(c), 2):
            seen.add(pair_key(i, c[i], j, c[j]))
    return [
        {names[i]: value_lists[i][a], names[j]: value_lists[j][b]}
        for i, a, j, b in possible_pairs(sizes, rules)
        if pair_key(i, a, j, b) not in seen
    ]


def main():
    parser = argparse.ArgumentParser(description="Choose test combinations from a case card.")
    parser.add_argument("card")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--check", action="store_true",
                        help="verify the card's cases and selection.possible against its dimensions")
    args = parser.parse_args()

    dims, warnings, card = load_dimensions(args.card)
    names = [name for name, _ in dims]
    value_lists = [values for _, values in dims]
    sizes = [len(values) for values in value_lists]
    rules = load_exclusions(card, dims)
    excluded = count_excluded(sizes, rules) if rules else 0
    possible = math.prod(sizes) - excluded
    if possible == 0:
        fail("the 'exclude' entries rule out every combination")
    if args.check:
        covers, without, labels = case_coverage(card, dims)
    if args.all:
        if possible > MAX_ALL:
            what = "full product" if rules is None else "number of combinations left after 'exclude'"
            fail(f"{what} is {possible}; --all refuses above {MAX_ALL}, use pairwise mode")
        rows = valid_rows(sizes, rules or ())
    else:
        rows = pairwise(sizes, rules or ())
    chosen = [
        {name: values[i] for name, values, i in zip(names, value_lists, row)}
        for row in rows
    ]
    report = {"possible": possible}
    if rules is not None:
        report["excluded"] = excluded
    report.update({
        "mode": "all" if args.all else "pairwise",
        "count": len(chosen),
        "warnings": warnings,
        "chosen": chosen,
    })
    problems = []
    if args.check:
        selection = card.get("selection")
        recorded = selection.get("possible") if isinstance(selection, dict) else None
        matches = isinstance(recorded, int) and not isinstance(recorded, bool) and recorded == possible
        uncovered = uncovered_units(dims, covers, args.all, rules or ())
        report["check"] = {"possible_matches": matches, "uncovered": uncovered, "cases_without_values": without}
        if not matches:
            shown = "missing" if recorded is None else repr(recorded)
            source = "the dimensions" if rules is None else "the dimensions less the 'exclude' entries"
            problems.append(f"selection.possible is {shown}, {source} give {possible}")
        if rules is not None:
            impossible = [label for label, cover in zip(labels, covers) if not completable(cover, sizes, rules)]
            report["check"]["impossible_cases"] = impossible
            if impossible:
                problems.append(f"case(s) {', '.join(impossible)} name values that 'exclude' rules out")
        if uncovered:
            unit = "combination(s)" if args.all else "value(s)" if len(dims) == 1 else "pair(s)"
            problems.append(f"{len(uncovered)} {unit} no case covers")
    for warning in warnings:
        print(f"ct-pairs: warning: {warning}", file=sys.stderr)
    print(json.dumps(report, indent=2, default=str))
    for problem in problems:
        print(f"ct-pairs: check: {problem}", file=sys.stderr)
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
