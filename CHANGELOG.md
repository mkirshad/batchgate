# Changelog

## 0.5.0 (2026-12-11)

Added
- Two experimental kinds of rule, off unless switched on with `Gate.fit(..., add=["product", "non_negative"])` or
  `batchgate fit --add product,non_negative`:
  - `product`: an amount is the product of two number columns, with a fixed number when there is one
    (`amount = qty x price`, `liters = 0.001 x qty x ml`), also per group of a small code column. Lines with an empty
    quantity or price are left out, and a return (negative quantity, negative amount) holds like any line.
  - `non_negative`: an amount column is never negative (`price never negative`), or negative on no more than its
    past share of lines. Inside one group of a code column (`amount never negative when kind=sale`) its break is a
    note and never blocks.
- Nothing changes unless they are switched on: the same rules, the same verdicts, the same rules file. A rules file
  holding them is format 4 and needs batchgate 0.5.0 or later; 0.4.0 refuses it with "written by a newer
  batchgate".

## 0.4.0 (2026-12-11)

Added
- `batchgate check --report out.json` and `--report out.md` (may be given more than once): the verdict as a file,
  for logs, tickets and GitHub job summaries. A report is written also when the check could not run (exit 2), saying
  why. `Verdict.to_dict()` gives the same verdict as plain Python values.
- Reading from a database: `batchgate check --sql "select ..." --db-env DB_URL` and
  `batchgate fit --sql "select ..." --db-env DB_URL --split-by DATE_COLUMN`, with the extra `batchgate[sql]`
  (SQLAlchemy). `--previous-sql` gives the batch accepted before. The connection string is read from the
  environment variable and is never printed or written to a report. The query runs inside a transaction that is
  rolled back, so it cannot change data.
- A GitHub Action (`uses: mkirshad/batchgate@v0.4.0`): checks a file, writes the reports, adds the Markdown report to
  the job summary and sets the output `verdict` (`pass`, `block`, `error`).
- `examples/`: demo data, a check before a load in Python, an Airflow DAG, a nightly script, a GitHub workflow.
- `Gate.kinds` and `Gate.describe_columns()`: how each column was read (amounts, codes, keys, dates). `batchgate fit`
  prints it, with a hint when whole-number columns were read as codes or keys and so take part in no sum.
- Notes that never block: columns the batch has and history did not; infinite values in number columns.
- `batchgate --version`; `python -m batchgate`; `--sep`, `--decimal` and `--encoding` for CSV files (`.tsv` files are
  read with tabs); `fit` expands a pattern such as `past/*.csv` itself, also in cmd and PowerShell.
- `fit` warns when history has fewer than 10 past batches: drift is noisy with so few.

Fixed
- These four can change a verdict from 0.3.1:
  - A batch sent again is recognised whatever the types of its whole-number columns. 0.3.1 hashed 7 and 7.0
    differently, so with history fitted from one file with `--split-by` (which gives a column floats as soon as one
    cell is empty on any day) an old batch sent again could pass. Rules files written by 0.3 keep their own hashing
    and give the verdicts they gave. A rules file written by 0.4.0 should be read by 0.4.0 or later: 0.3 reads it but
    does not recognise a batch sent again.
  - A batch day that carries a time or a time zone (a scheduler's run time) blocked every batch. Only the date as
    written counts now, in `check` and in the days of `fit`'s history.
  - Time columns with a time zone: the batch-day rule was not learned, and a zoned column beside a plain one stopped
    `fit`. The zone is dropped and the time as written is kept, in history as in the checked batch.
  - `decimal.Decimal` columns (as databases give NUMERIC) were read as text keys, so no sum rule was learned. They
    are read as numbers.
- A column mixing numbers and text stopped `fit`; it is now a code column like any other.
- Wrong inputs are refused with one plain line (exit 2 on the command line) instead of an error that asked for a
  bug report: history that is not a list of batches, past batches with different columns, column names that are not
  text or repeat, `kinds=` (or `--numeric`) naming a column history does not have or an unknown kind.
- Empty past batches are left out, with a warning; the minimum of 5 counts batches with rows.
- An empty batch prints one line, `BLOCK: the batch is empty`. A CSV file of 0 bytes is an empty batch.
- Clear messages for a rules file written by a newer batchgate, a `.parquet` file with no reader installed, a file
  that is not UTF-8, and a batch none of whose columns are in history (wrong `--sep`?).

## 0.3.1 (2026-12-07)

Added
- `batchgate info [rules.json]`: prints the versions in use and, for a rules file, counts only (no column names,
  no values), to paste into a bug report.
- A bug report form on GitHub that asks for that output.

Changed
- The command line exits with 2 when it could not do its work (a file not found, a wrong option, too little
  history), with a one-line message instead of a Python traceback. Exit code 1 now always means a blocked batch.
- An unexpected error still shows its traceback, exits with 2, and says where to report it.

Fixed
- `batchgate drop` and `Gate.drop()` with a number that is not a rule: 0 named the last rule as dropped and removed
  nothing, and a number past the end crashed. Both are now refused with a message.

## 0.3.0 (2026-12-06)

Added
- Check `resend_hash`, on by default: blocks a batch whose rows, dates left out, were already delivered (yesterday's
  file sent again with today's date, or an old batch sent again). `Gate.check(..., previous=...)` and
  `batchgate check --previous` take the batch accepted before this one.
- Check `completeness_all`, on by default: the drift log also watches how full every text, date and key column is,
  so such a column cannot be emptied unseen.
- Experimental checks, off by default: `presence` (a value present in every usual past batch is gone or nearly
  gone) and `unit_signature` (a column or one group of it moved by a unit-conversion constant).
  `Gate.fit(add=[...])` and `batchgate fit --add` switch them on.
- `Gate.fit(skip=[...])` and `--skip` also take the names of default checks to leave out.
- `Break.source` says which check raised a break; `Verdict.drift_parts` gives the drift score with and without the
  added completeness metrics.

Changed
- The drift log reads column kinds from all of history, as the rule search does, not from the first past batch.
  A first batch that was very small could make it watch the wrong columns.
- Rules file format 3 when a check is stored. Files from 0.1 and 0.2 still load and run without the new checks;
  0.2 cannot read a format 3 file.
- A gate fitted with default settings can give different verdicts from 0.2. To get rules and drift log only, fit
  with `skip=["resend_hash", "completeness_all"]`.

## 0.2.0 (2026-12-04)

Fixed
- Text columns were ignored on pandas 3 (its new `str` type was not recognised), so they got no known-values rule.
- A date or number column arriving as text (as from a CSV) crashed the check. Columns are now read as the type
  they had in history; values that cannot be read that way are reported as a broken rule ("net holds numbers").
- Sum rules were not learned on large amounts (millions with cents): the search now uses full precision.
- A reference table given as text while the column holds numbers (or the reverse) blocked clean batches.
- An empty batch is now blocked with its own reason.

Added
- Rule `unique`: a key column has no repeated values inside a batch.
- Rule `no_duplicate_rows`: no row is an exact copy of another.
- Rule `determines`: each value of one column goes with one value of another (store -> region).
- `Gate.fit(skip=[...])` and `batchgate fit --skip` to leave rule kinds out; `Gate.drop()` and `batchgate drop`
  to remove single rules; `batchgate show` numbers the rules.
- `Gate.fit(kinds={...})` and `batchgate fit --numeric` for whole-number amount columns.
- `drift_block=None` and `batchgate check --rules-only`: never block on drift alone.
- The command line reads plain date columns in CSV and JSON files as dates.
- Tests run on pandas 1.5, 2 and 3.

Changed
- Rules file format 2 (stores column types). Files from 0.1.0 still load.
- Learning is faster on wide tables (columns that are clearly not totals are skipped early).

## 0.1.0 (2026-12-04)

First version: sum, reference, domain, order, zero-when, not-null and batch-day rules; drift log; command line.
