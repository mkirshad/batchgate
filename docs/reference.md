# Reference

Everything batchgate takes and gives, in one place. What of this is promised to stay is in
[stability.md](stability.md); what was measured is in [results.md](results.md).

## Python

```python
from batchgate import Gate, Verdict, Break
```

| Call | What it does |
|---|---|
| `Gate.fit(history, refs=None, skip=(), kinds=None, add=(), min_hold=None, *, drift_warn=3.0, drift_block=8.0)` | Learns the rules from past batches and returns a gate. |
| `gate.check(df, day=None, refs=None, previous=None)` | Checks one batch and returns a `Verdict`. |
| `gate.bad_rows(df, day=None, refs=None, max_rows=10000)` | The rows that broke a rule, as a DataFrame. |
| `gate.drop(*numbers)` | Removes rules by their number in `describe()`; returns their texts. |
| `gate.drop_value(column, value)` | Lets one value go from `presence` (and `absent_values`); returns `"column=value"`. |
| `gate.describe()` | The rules as numbered lines of text. |
| `gate.describe_columns()` | How each column was read, as lines of text. |
| `gate.save(path)` | Writes the rules file. |
| `Gate.load(path)` | Reads a rules file. |
| `gate.audit(batches, refs=None)` | Experimental: which rules break on later clean batches. |

The arguments of `fit`:

- `history`: a list of `(day, DataFrame)` pairs or of DataFrames, one per past batch, oldest first. At least 5
  batches with rows; 30 or more is better. A day may carry a time or a time zone: only the date as written counts.
  `20240401` is 1 April 2024, and `2014Q2` is the day that quarter begins.
- `refs`: `{name: set of valid keys}` for reference tables.
- `skip`: rule kinds to leave out (`sum`, `reference`, `domain`, `order`, `zero_when`, `not_null`, `batch_day`,
  `unique`, `no_duplicate_rows`, `determines`, `constant`) and default checks to leave out (`completeness_all`,
  `presence`, `resend_hash`).
- `kinds`: `{column: "numeric" | "code" | "other"}` to overrule how a column is read.
- `add`: experimental checks (`absent_values`, `unit_signature`, `row_count`) and experimental rule kinds
  (`product`, `non_negative`, `not_after_day`).
- `min_hold`: experimental. Keep a rule that held on at least this share of rows in every past batch, 0.5 to 1.
- `drift_warn`, `drift_block`: the two limits of the drift score, by name only. `drift_block=None` never blocks on
  drift alone.

The arguments of `check`: the batch; its `day` (needed for the rules about the batch's day); the same `refs`;
`previous`, the batch accepted before this one, which catches the same file delivered again.

`gate.kinds` is a dict: how each column was read (`numeric`, `code`, `other` or `time`).

A `Verdict` has `block` (True or False), `reasons` (a list of texts), `breaks` (a list of `Break`), `drift_z`,
`drift_metric` and `drift_parts`. `str(verdict)` is the text the command line prints, and `verdict.to_dict()` gives
plain values for JSON: `verdict`, `block`, `reasons`, `breaks` and `drift`.

A `Break` has:

| Field | Meaning |
|---|---|
| `rule` | The rule or the check's finding, as text. |
| `rate` | The share of rows that broke it (for `absent_values`, the share of values). |
| `tolerance` | The worst rate in history; for `presence`, the smallest share the value had. |
| `level` | `clear`, `slight` or `note`. A note never blocks. |
| `source` | `rule`, `batch` (a note about the batch itself) or the name of the check that said it. |
| `floor` | True when `tolerance` is a smallest share to keep, not a largest rate. |
| `rows` | How many rows broke it; None where the break is not about rows. |

Input that cannot be used raises `ValueError`: fewer than 5 past batches, an unknown name in `skip` or `add`, a day
that is no day, a reference table the rules need and `refs` lacks, a rule number or a value that is not there.

## Command line

Every command exits with 2 when it could not do its work. `batchgate --version` prints the version, and
`python -m batchgate` is the same command.

### `batchgate fit`

```bash
batchgate fit past1.csv past2.csv -o rules.json --ref stores=stores.csv:store_id
batchgate fit "past/*.csv" -o rules.json
batchgate fit history.parquet --split-by order_date -o rules.json
batchgate fit --sql "select ..." --db-env DB_URL --split-by order_date -o rules.json
```

| Option | Meaning |
|---|---|
| `-o`, `--out` | The rules file to write. Required. |
| `--split-by` | A date column: one batch per calendar day of it. Dates as text, quarters (`2014Q2`) and whole-number days (`20240401`) are read. |
| `--ref` | A reference table, `NAME=path:COLUMN`. May be repeated. |
| `--skip` | Rule kinds or default checks to leave out, comma separated. |
| `--numeric` | Whole-number columns to treat as amounts, comma separated. |
| `--add` | Experimental checks and rule kinds to switch on, comma separated. |
| `--min-hold` | Experimental: the share of rows a rule must hold on in every past batch, 0.5 to 1. |
| `--sql`, `--db-env` | Read the batches with this query; the connection string is in the named environment variable. |
| `--sep`, `--decimal`, `--encoding` | For CSV files: the separator (`";"` or `tab`), the decimal mark, the text encoding. |

Files may be `.csv`, `.tsv`, `.json`, `.jsonl` or `.parquet`. One file per batch, oldest name first, or one file
with `--split-by`.

### `batchgate check`

```bash
batchgate check today.csv -r rules.json --ref stores=stores.csv:store_id --day 2024-04-01 --previous yesterday.csv
```

Exit code 0: the batch passes. 1: it is blocked. 2: the check could not run.

| Option | Meaning |
|---|---|
| `-r`, `--rules` | The rules file. Required. |
| `--day` | The batch's day. A time is ignored. |
| `--ref` | A reference table, `NAME=path:COLUMN`. |
| `--previous` | The batch accepted before this one. |
| `--rules-only` | Never block on drift alone. |
| `--report` | Write the verdict to this file, `.json` or `.md`. May be repeated. |
| `--bad-rows` | Write the rows that broke a rule to this `.csv` file. It holds real rows of the batch. |
| `--log` | Add the verdict as one line to this `.jsonl` file. |
| `--sql`, `--previous-sql`, `--db-env` | Read the batch, and the one before it, from a database. |
| `--sep`, `--decimal`, `--encoding` | For CSV files. |

### `batchgate show`

`batchgate show rules.json` lists the rules, numbered. When the file holds `presence`, a last line says how many
values it holds. `batchgate show rules.json --values` lists those values, column by column.

### `batchgate drop`

`batchgate drop rules.json 4 7` removes rules by their number in `show`.
`batchgate drop rules.json --value store=117` lets one value go from `presence`, for a store that has closed.
`--value` may be repeated and may stand beside numbers. If one of them cannot be dropped, nothing is. Write the
value as `show --values` prints it (`117`, not `117.0`); the column's name ends at the first `=`.

### `batchgate log`

`batchgate log verdicts.jsonl` shows a file written by `check --log`: how many checks passed, were blocked or could
not run, the last checks, and on how many checks each rule was broken or noted. `--last N` looks at the last N
checks only.

### `batchgate info`

`batchgate info rules.json` prints the versions in use and counts from the rules file, with no column name and no
value: paste it into a bug report.

### `batchgate audit` (experimental)

`batchgate audit rules.json newer.csv --split-by order_date` lists the rules that broke on later batches you know
to be clean. It changes nothing. It takes `--split-by`, `--ref`, `--sql`, `--db-env`, `--sep`, `--decimal` and
`--encoding` as `fit` does.

## The files it writes

**The rules file** (`rules.json`) holds the rules, the drift log and what the checks beside the rules learned. It
holds real values of your data (allowed codes, key-to-value pairs, column names). Its inner form is not promised;
that it keeps loading is.

**The JSON report** (`--report out.json`, or `verdict.to_dict()` in Python):

| Field | Meaning |
|---|---|
| `batchgate` | The version that wrote it. |
| `checked` | `batch` (the file's name), `rules`, `day`, `rows`. |
| `verdict` | `pass`, `block` or `error`. |
| `block` | true, false, or null when the check could not run. |
| `reasons` | Why it was blocked, as texts. |
| `breaks` | One entry per break, with the fields of a `Break` above. |
| `drift` | `z`, `metric` and `parts`. |

When the check could not run, the report has `batchgate`, `verdict` (`error`), `block` (null) and `error`, the
message that was printed. A report whose name ends in `.md` is the same verdict as Markdown.

**A line of the verdict log** (`--log verdicts.jsonl`): `batchgate`, `at` (the time, UTC), `batch`, `rules`,
`rules_id` (a fingerprint of the rules file), `day`, `rows`, `verdict`, `block`, `reasons`, `breaks` and `drift`
(`z` and `metric`). The line of a check that could not run has `batchgate`, `at`, `batch`, `rules`, `day`,
`verdict` (`error`), `block` (null) and `error`, the message that was printed; and `reached` (`pass` or `block`)
when the verdict was reached before the error, for example when a report could not be written.
The log holds no row of the batch.

**The bad-rows file** (`--bad-rows out.csv`): the rows that broke a rule, at most 10,000, as they were given, with
two columns in front: `batchgate_row` (1 is the batch's first row) and `batchgate_rules` (what that row broke).

## The GitHub Action

The README shows the step. Its inputs:

| Input | Default | Meaning |
|---|---|---|
| `file` | required | The batch to check. |
| `rules` | required | The rules file. |
| `day` | empty | The batch's day. |
| `previous` | empty | The batch accepted before this one. |
| `refs` | empty | Reference tables, one `NAME=path:COLUMN` per line. |
| `rules-only` | `false` | `true` never blocks on drift alone. |
| `report` | `batchgate-report.json` | Where the JSON report goes; a Markdown report is written beside it. |
| `log` | empty | A `.jsonl` file that gets one line per check. |
| `python-version` | `3.12` | The Python it installs. This default may change. |

The step fails when the batch is blocked or the check could not run. It adds the report to the job summary and sets
the output `verdict` to `pass`, `block` or `error`.
