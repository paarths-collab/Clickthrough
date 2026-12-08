#!/usr/bin/env python3
"""Choose test combinations from a case card's `dimensions` mapping.

Usage:
    python3 ct-pairs.py CARD.yaml [--all]

Prints JSON: possible (full product), mode, count, warnings, chosen ({dim: value} each).
Default is a deterministic greedy all-pairs set; --all lists every combination
and refuses above 10,000. See docs/pairwise.md for what pairwise does not cover.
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
    """Return (list of (name, values), warnings)."""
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
    return result, warnings


def pair_key(dim_a, val_a, dim_b, val_b):
    """Canonical key for one pair of (dimension index, value index)."""
    return (dim_a, val_a, dim_b, val_b) if dim_a < dim_b else (dim_b, val_b, dim_a, val_a)


def pairwise(sizes):
    """Greedy all-pairs rows, as tuples of value indexes, one per dimension."""
    k = len(sizes)
    if k == 1:
        return [(v,) for v in range(sizes[0])]
    uncovered = {
        pair_key(i, a, j, b)
        for i, j in itertools.combinations(range(k), 2)
        for a in range(sizes[i])
        for b in range(sizes[j])
    }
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

            row[c] = max(range(sizes[c]), key=gain)
        for p, q in itertools.combinations(range(k), 2):
            uncovered.discard(pair_key(p, row[p], q, row[q]))
        rows.append(tuple(row))
    return rows


def main():
    parser = argparse.ArgumentParser(description="Choose test combinations from a case card.")
    parser.add_argument("card")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()

    dims, warnings = load_dimensions(args.card)
    names = [name for name, _ in dims]
    value_lists = [values for _, values in dims]
    sizes = [len(values) for values in value_lists]
    possible = math.prod(sizes)
    if args.all:
        if possible > MAX_ALL:
            fail(f"full product is {possible}; --all refuses above {MAX_ALL}, use pairwise mode")
        rows = itertools.product(*(range(s) for s in sizes))
    else:
        rows = pairwise(sizes)
    chosen = [
        {name: values[i] for name, values, i in zip(names, value_lists, row)}
        for row in rows
    ]
    report = {
        "possible": possible,
        "mode": "all" if args.all else "pairwise",
        "count": len(chosen),
        "warnings": warnings,
        "chosen": chosen,
    }
    for warning in warnings:
        print(f"ct-pairs: warning: {warning}", file=sys.stderr)
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
