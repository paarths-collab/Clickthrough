# Pairwise combinations (`ct-pairs.py`)

`ct-pairs.py` (in an installed project, `.clickthrough/bin/ct-pairs.py`) reads the `dimensions` mapping of a case card and prints
the combinations to test as JSON.

## Usage

```bash
python3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml          # all-pairs set
python3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml --all    # every combination
python3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml --check  # verify the card's cases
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

## Check a card's selection (--check)

A case can name the dimension values it uses in an optional `values` mapping:

```yaml
dimensions:
  role: [owner, member]
  plan: [free, paid]
selection:
  possible: 4
cases:
  - id: S001-C01
    values: {role: owner, plan: free}
  - id: S001-C02
    values: {role: member, plan: paid}
```

```bash
python3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml --check
python3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml --all --check
```

`--check` prints the usual output plus a `check` field, and validates:

- Each `values` is a mapping. Every key is a dimension of the card and every
  value is one of that dimension's values. A YAML `true` is not the string
  `"true"`. Any violation is an error that names the case, dimension and value.
- `cases`, when present, is a list of mappings.
- `selection.possible` equals the product of the value counts. A missing or
  non-integer `selection.possible` does not match.
- Every pair is covered by some case. A case covers a pair when its `values`
  names both. With `--all`, every full combination must be covered, and a case
  covers one only when its `values` names every dimension. A card with one
  dimension needs every value covered.

The `check` field has three keys:

- `possible_matches`: `true` when `selection.possible` equals `possible`.
- `uncovered`: the pairs (or, with `--all`, the combinations) no case covers,
  each a `{dimension: value}` mapping, in the order of the card's dimensions
  and values.
- `cases_without_values`: the ids of cases that have no `values`. They do not
  fail the check by themselves; the pairs they would have covered show up in
  `uncovered`.

The exit code is 1 when `uncovered` is not empty or `possible_matches` is
`false`, and 0 otherwise. Each problem is also printed to stderr. Input errors
exit 1 with no JSON. Without `--check`, the output is the same as before.

A passing check says the recorded cases name values that cover every pair. It
does not prove the tests actually exercise those values.

## Feature flags

A feature flag can be a dimension of a case card, so each flag value gets its
own flow, test and receipt. This holds only when the test itself sets the flag
for its own requests (a header, a cookie, a query parameter or a test-only
switch) and checks on screen that the flag state took effect. A flag read when
the server starts needs a separate `ct-run-all.py` run per value, and the
receipt does not record which value was live: `run.env` in `flows.yaml` lists
variable names for the whole stack, not a value per flow. Two flows "flag on"
and "flag off" against one running stack would both pass with the same value.

## What pairwise does not guarantee

Pairwise selection reduces the number of combinations, but it does not
guarantee finding defects that need three or more specific values together.
A bug that only appears when `role=other_tenant`, `state=populated` and
`plan=paid` all hold can be missed by a pairwise set that covers each of those
pairs in other rows.

So use pairwise selection for ordinary coverage. For high-risk areas such as
permissions and money, test every combination (`--all`, when the product is
at most 10,000), and record the reason in the case card.
