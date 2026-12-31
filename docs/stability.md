# What batchgate 1.0 promises

batchgate 1.0.0 is the code of 0.8.0, the last version that changed anything. This page says what stays the same
in every release from 1.0 until 2.0, and what does not. Tests hold each promise: `tests/test_surface.py`, and for
the rules files the files of each version stored in `tests/data/compat` with the verdicts that version gave.

## Promised from 1.0 until 2.0

**Rules files.** A rules file written by 0.8.0 or by any 1.x loads in every later 1.x and gives the same verdict
with the default checks. Files written by 0.3.1 to 0.7.0 keep loading and keep the verdicts those versions gave,
but for the two fixes of 0.8.0 that the changelog names: a day given as a whole number, and a value spelled two
ways in one batch. Files of 0.2 to 0.3.0 load today and are not promised: fit again.

**Python.** `Gate`, `Verdict`, `Break` and `__version__`, as exported by `batchgate`:

- the methods of `Gate`: `fit`, `check`, `bad_rows`, `drop`, `drop_value`, `describe`, `describe_columns`, `save`
  and `load`, with their arguments;
- `gate.kinds`, how each column was read;
- the fields of `Verdict` and `Break`, and `Verdict.to_dict()`;
- `ValueError` for input that cannot be used, in the cases the [reference](reference.md) lists. A rules file that
  is missing or is not a rules file raises what Python raises for it.

`describe` and `describe_columns` give lines of text for people; their words are not promised.

**Command line.** The commands `fit`, `check`, `show`, `drop`, `log` and `info` with their options,
`python -m batchgate`, and the exit code of `check`: 0 the batch passes, 1 it is blocked, 2 the check could not
run. Every command exits with 2 when it could not do its work.

**Files it writes.** The fields of the JSON report, of a line of the verdict log and of the bad-rows file, and the
values they take: `pass`, `block`, `error`; `clear`, `slight`, `note`. A field may be added. None is renamed or
removed.

**The GitHub Action.** Its inputs with their defaults, and its output `verdict`. One default is left free: the
Python version it installs.

**The package.** The extras `parquet` and `sql`; Python 3.10 and later, pandas 1.5 and later. Dropping an old
version of either is a minor release, and the changelog names it.

**Verdicts.** A default verdict changes only as a fix that the changelog names. These limits are part of that
promise:

| Limit | Value |
|---|---|
| Drift is unusual; a slightly broken rule then blocks | z 3 |
| Drift alone blocks | z 8 |
| A rule is kept when it held in every past batch on | 98% of rows |
| A rule is clearly broken above | 3 times its worst past rate, and at least 1 point above it |
| A rule is slightly broken above | 1.5 times its worst past rate, and at least 0.2 points above it |
| `presence` holds a value that had, on most past days, | 20 rows or more |
| `presence` blocks when the value's share of rows falls under | a third of its smallest past share |
| ... and only in a batch where, at its usual share, the value is | due 20 rows or more |

The default checks are the learned rules, the drift log, `completeness_all`, `resend_hash` and `presence`.

What goes, warns first and goes in 2.0.

## Experimental: outside the promise

- What `add=` and `--add` switch on: the checks `absent_values`, `unit_signature` and `row_count`, and the rule
  kinds `product`, `non_negative` and `not_after_day`. The option stays; the names it takes may change.
- `min_hold=` and `--min-hold`.
- `Gate.audit` and `batchgate audit`.

If a later 1.x no longer knows an experimental part that a rules file holds, it loads the file, leaves that part
out and says so in a note. It does not stop, and the default checks give their verdict as before.

## Not promised

- The words of messages, notes and rule texts. A script should read the exit code or the fields of the report.
- Everything else inside the package: `batchgate.rules`, `batchgate.added`, `batchgate.drift`, `batchgate.cli`,
  and the inner form of the rules file.
- Type hints. The package has none that a type checker may rely on.
- The exit code when the program that reads batchgate's output has gone before batchgate ends (a closed pipe).
  Python then ends with a code of its own, which is not 0.
- That an earlier version reads a rules file a later one wrote. 0.7.0 does read a file of 0.8.0; it leaves out
  what it does not know (`absent_values`, and the rule of `presence` for small batches).
- A catch rate on your data. The [results](results.md) say what was measured, on which data, and where it missed.
