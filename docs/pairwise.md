# Pairwise combinations (`ct-pairs.py`)

`scripts/ct-pairs.py` reads the `dimensions` mapping of a case card and prints
the combinations to test as JSON.

## Usage

```bash
python3 scripts/ct-pairs.py .clickthrough/cases/S001.yaml          # all-pairs set
python3 scripts/ct-pairs.py .clickthrough/cases/S001.yaml --all    # every combination
```

Needs Python 3 and PyYAML (`pip install pyyaml`).

The output has five fields:

- `possible`: the number of full combinations (the product of the value counts).
- `mode`: `pairwise` or `all`.
- `count`: how many combinations were chosen.
- `warnings`: a list of strings, empty when there is nothing to flag. Each
  warning is also printed to stderr. See "Quote words YAML reads as booleans".
- `chosen`: the combinations, each a `{dimension: value}` mapping.

Default mode is a deterministic greedy set in which every value of every
dimension appears with every value of every other dimension in at least one
chosen combination. The same card always gives the same output.

`--all` lists every combination. It refuses with an error when the full product
is above 10,000; use the default mode for larger cards.

A card with a single dimension returns each of its values once.

The script rejects a card with a missing or empty `dimensions` mapping, a
dimension with no values, duplicate values, or a non-scalar value (a list or a
mapping), and reports which dimension is wrong. It also rejects two dimension
names that are the same once written as text, such as `1` and `"1"`, or `true`
and `"True"`. Output is keyed by the text form of each name, so such a pair would
silently drop one dimension.

## Quote words YAML reads as booleans

YAML 1.1, which PyYAML follows, turns unquoted `on`, `off`, `yes`, `no`, `true`
and `false` into booleans and `null` or `~` into null. A dimension written as

```yaml
dimensions:
  notifications: [on, off]      # becomes [true, false]
```

is tested with the values `true` and `false`, not the words `on` and `off`. That
can hide the real values your product expects. Quote the words:

```yaml
dimensions:
  notifications: ["on", "off"]
```

When a dimension has a boolean or null value, or a dimension name is a boolean or
null, the output carries a `warnings` entry naming it, and the same text goes to
stderr. The run still succeeds, because genuine booleans such as `[true, false]`
are legitimate. Check the warning against what you meant, and quote the words if
they were words.

## What pairwise does not guarantee

Pairwise selection reduces the number of combinations, but it does not
guarantee finding defects that need three or more specific values together.
A bug that only appears when `role=other_tenant`, `state=populated` and
`plan=paid` all hold can be missed by a pairwise set that covers each of those
pairs in other rows.

So use pairwise selection for ordinary coverage. For high-risk areas such as
permissions and money, test every combination (`--all`, when the product is
at most 10,000), and record the reason in the case card.
