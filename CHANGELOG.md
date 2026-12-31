# Changelog

## 1.0.0 (2026-12-31)

The stable version. The code is that of 0.8.0: no check, no verdict, no command and no file changed.

- From this version until 2.0 the rules files, the Python names, the commands, the exit codes, the fields of the
  reports and the inputs of the GitHub Action stay as they are. `docs/stability.md` has the full text, with what is
  experimental and what is not promised, and `tests/test_surface.py` holds it.
- The GitHub Action can be pinned as `mkirshad/batchgate@v1`, a tag that moves to the newest 1.x, or by an exact
  tag such as `@v1.0.0`.
- The package is marked "Production/Stable".
- The source package no longer holds the test files, which could not run without their data.

## 0.8.0 (2026-12-31)

The last release before 1.0 that changes anything. What 1.0 promises to keep is written down in
`docs/stability.md`, and `tests/test_surface.py` holds it.

A rules file of any version keeps the verdicts it gave, but for two things named below: the readings of whole-number
days, and a value spelled two ways in one batch (which only the experimental `presence` of 0.7.0 looked at).
The rules file stays format 5. 0.7.0 reads a file that 0.8.0 wrote; it leaves out what it does not know:
`absent_values`, and the rule for small batches.

**These can change a verdict**

- **A new fit holds `presence`.** A value that had 20 rows or more on most past days (a region, a carrier, a large
  store) blocks the batch when it is gone or has under a third of its smallest past share of rows. Smaller falls are
  notes. `--skip presence` (`skip=["presence"]`) gives the fit of 0.7.0. A rules file fitted before 0.8.0 is as it
  was: it gets `presence` when you fit again.
- `presence` blocks only in a batch where the value is due 20 rows or more, at its usual share of the rows. In a
  batch far smaller than the past ones a value has few rows, or none, by chance: the fall is then a note that says
  `too few rows today to block`. The usual shares are a new key of the rules file. A rules file of 0.7.0 that holds
  `presence` has none, and keeps the verdicts it gave.
- While it was experimental, `presence` had a second line: the count of always-present values that are absent
  today. That line is now a check of its own, `absent_values`, and stays experimental (`--add absent_values`). On
  made-up data whose values have only a few rows a day it blocked clean batches (36 of 3,000; in the worst history
  7 of 100): a value that was in every past batch by luck misses a day by luck. On five real data sets it added no
  false block. `--add presence` is still accepted and adds nothing; for both lines, add `absent_values`. A rules
  file of 0.7.0 that holds `presence` keeps both lines.
- A day given as a whole number of 8 digits that is a date (`20240401`, also as `20240401.0`) is read as that date.
  Until now it was read as 1 January 1970, without a word: rules that compare a date with the batch's day then broke
  on every row. Every other number is read as before.
- A column of whole-number days is read as those days. `fit --split-by` and `audit --split-by` read it as moments of
  one day in 1970 until now, found one batch and refused. A check read a batch's column the same way where the rules
  hold that column as a date, so a rule about the batch's day broke on every row. A number of 8 digits that is no
  date (`20240431`) is refused by `fit` and counted as "holds dates" by a check. `audit` hands each day to the check
  with the numbers as a nightly file brings them.

Added
- `batchgate drop rules.json --value store=117` and `Gate.drop_value("store", 117)` let one value go from
  `presence` (and from `absent_values`) without a new fit, for a store that has closed. `--value` may be repeated
  and may stand beside rule numbers; if one of them cannot be dropped, nothing is.
- `batchgate show rules.json` says in a last line how many values `presence` holds, and
  `batchgate show rules.json --values` lists them, column by column.
- A note that never blocks: `resend_hash did not run: the batch lacks a, b`, when the batch lacks a column that check
  reads. Until now the check was silent then, and a batch sent again passed it unseen. Rules files of 0.3.1 and later
  give the note too.
- The GitHub Action takes `log`, the `.jsonl` file of `--log`.
- `docs/reference.md` (every command, option and field), `docs/results.md` (every measurement) and
  `docs/stability.md`. The README is shorter and points to them. `examples/make_week.py` makes a week of nightly
  files, some of them faulty.

Changed
- `Gate.fit` takes the two drift limits by name: `drift_warn=3.0, drift_block=8.0`. It took them before too, through
  `**kw`; any other name was an error then and is one now.
- A report that cannot be written after the verdict (`--report` into a folder that is gone, a full disk): the exit
  code is 2 as before, and the check's line in the `--log` file now agrees with it. It is an error line that says
  `the report could not be written: ...` and names the verdict that was reached in a new field, `reached` (`pass` or
  `block`). In 0.7.0 that line held the verdict, as if the check had gone well. The line is now written after the
  reports.
- The line of a check that could not run holds the batch's day (`day`), when `--day` was given and can be read.
  `batchgate log` shows it.
- The line `always-present values absent: 1 of 49 (...)` said `2.04% of rows`. It is a share of values and says so,
  in the verdict and in the Markdown report. The fields of the JSON report are as they were.

Fixed
- `presence` counted a value that is spelled two ways in one batch (`N` and `N `, `7` and `"7"`) by the last spelling
  it met, and could take a value for gone that was there. The spellings are counted together, in a fit and in a check.
- A value that the terminal cannot show (an Urdu name on a Windows terminal in cp1252) stopped `check` with exit code
  2 after the verdict was reached, and stopped `show`. It is printed escaped (`\u0634`), and the exit code is the
  verdict's.
- A batch with rows and no columns stopped with an error of numpy on pandas 3.0. It is blocked, as on pandas 3.1:
  every rule that reads a column says `(column missing)`.
- A rules file written before 0.6.0 stopped with a `TypeError` on a nullable number column (`Float64`) that holds
  infinite values. It is judged as a plain number column with the same values.
- pandas reads more texts as a quarter than `2014Q2` (` 1Q1`, `1Q-5`), and pandas 3.1 warned for each when it was
  the batch's day. They are read as before, to the same day, without the warning: 405,816 texts were compared with
  0.7.0 on pandas 3.0 and 3.1.
- A column of quarters (`2014Q2`): on pandas 2 and later, `fit` and `audit` with `--split-by` printed a warning of
  pandas for the whole column, and so did a check of a batch that brings the column as text where the rules hold it
  as a date. The batches and the verdicts are as before, without the warnings, and no longer rest on a reading pandas
  will drop.
  A column of days with a quarter further down is judged as before: from pandas 2 on the quarter is no date there
  (pandas 1.5 reads it as one).
- A line of the drift log's code that could never run is gone (a metric the batch lacks gets no score: a broken
  rule or a note says that the column is lost). No score changes.

Checked on GitHub now also on Python 3.11 and on pandas 3.0 (until now pandas 3 meant the newest).

## 0.7.0 (2026-12-27)

No verdict changes: the same batches are blocked and passed, for the same reasons, with a rules file of any version. A
verdict may only gain the one new note below. The rules file stays format 5, so 0.6.0 reads a file that 0.7.0 wrote.

Added
- `batchgate check ... --log verdicts.jsonl` adds one line per check to a file: the time (UTC), the file names of the
  batch and of the rules, a fingerprint of the rules file, the day, the row count, the verdict with its breaks, and the
  largest drift z. A check that could not run is a line too, with the message that was printed. The log holds no row
  of the batch. Checks that finish at the same moment each get their line (the line is added under a lock).
  A log that cannot be written gives a warning and leaves the verdict and the exit code as they are.
- `batchgate log verdicts.jsonl [--last N]` shows such a file: how many checks passed, were blocked or could not run,
  the last checks, and on how many checks each rule was broken or noted. Command line only.
- A note that never blocks: `columns of history not in the batch: a, b`, when the batch lacks columns that history had
  and no broken rule already names as missing. Until now a batch that lacked a column no rule reads passed without a
  word. Rules files of 0.2.0 and later give the note too.

Fixed
- pandas 3.1 warned when the batch's day was given as a quarter (`2014Q2`), which pandas will stop reading. It is read
  as before, as the day the quarter begins, without the warning.

Measured
- One test on data not seen before, planned in writing and run once on the frozen code: City of Chicago taxi trips,
  January to June 2024 (3,163,930 rows). The default fit blocked 2 of 91 clean days and caught 558 of the 720 faulty
  batches of the README's table (77.5%); on the three data sets it was built on, 0.6.0 caught 83.3% to 95.8%.
- The experimental parts, each against a mark fixed beforehand: none blocked a clean day more. `presence` met its gain
  mark (the most frequent company gone: 30 of 30 days, against 1 of 30 without it). `row_count` (68 of 90, mark 90%),
  `unit_signature` (9 of 30, as without it) and `min_hold` (no batch changed between pass and block) did not.
  `non_negative` and `audit` had nothing left to show, `not_after_day` learned no rule, and the data holds no
  `product`. All parts stay experimental in 0.7.0; the README has every number.
- No check and no fit stopped with an error.

> This site provides applications using data that has been modified for use from its original source,
> www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the
> content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this
> site is subject to change at any time. It is understood that the data provided at this site is being used at one’s
> own risk.

## 0.6.0 (2026-12-25)

A rules file written by an earlier version keeps the verdicts it gave; only notes may be added. A new fit writes
format 5, which 0.5.0 refuses with "written by a newer batchgate".

**These can change a verdict**, each of them only after a new fit:
- The drift log:
  - more rows than history is not drift: the row count is not judged above the mean of history, and in such a batch a
    count of different values above its mean is judged as if the batch had the usual number of rows;
  - limits are wider when there are under 29 past batches, most of all with 5 to 10;
  - a metric that had no spread in history gives no z;
  - the row count and the counts of different values are judged with a spread of at least 1% of their mean (a count of
    different values that never moved gives no z). On a feed with a steady number of rows, a batch a few percent short
    is unusual and one about 8% short is blocked (with 29 or more past batches);
  - infinite values are left out of means and spreads, in history and in the checked batch.
- The rule `constant`: an amount column that held one value in all of history, with at least 30 values in every past
  batch, must keep it (`rate is always 0.175`). On 0.5.0 a clean batch could be blocked through such a column (five
  rows short of the usual, z in the billions), and a batch in which its value had changed could pass.
  `skip=["constant"]` leaves the rule out.
- Row hashes (`resend_hash`) are kept for the last 90 past batches. A batch from further back that is sent again is
  caught only when it is given as `previous=`. A year of history no longer makes a rules file of several megabytes.

More friendly
- `batchgate check --bad-rows out.csv` and `Gate.bad_rows(df, day, refs)`: the rows that broke a rule, with their row
  number and the rules each one broke. The file holds real rows of the batch.
- A broken rule says how many rows broke it: `Break.rows`, `"rows"` in the JSON report, and
  `(3 rows, 0.15%; history at most 0.00%)` in the printed verdict.
- A rule broken on fewer rows than the limit of a slight break is now a note with its count. The five largest are
  listed and the rest counted. A note never blocks.
- A note when the rules are more than 90 days old. The rules file records when it was fitted and on which days, and
  `batchgate info` shows it.
- One plain warning from `fit` when past batches hold infinite values, instead of numpy's own.
- `--report` is refused with exit code 2 when its path is the batch, the rules file, a `--ref` file or the
  `--previous` file. Until now `--report rules.json` wrote the report over the rules.

More mature
- A batch with more rows than any past batch gets a note, and growth is not judged as drift by the row count or by the
  counts of different values. Fewer rows still count as drift. A batch that grows and also shifts its amounts can
  still drift.
- The rules files of 0.3.1, 0.4.0 and 0.5.0 are tested to give the verdicts those versions gave, and sums learned per
  group have tests.

Richer (all experimental, off unless asked for, with no result on unseen data yet)
- `row_count` (`add=["row_count"]`, `--add row_count`): far fewer or far more rows than usual, judged by weekday when
  history has at least 4 batches of it.
- `batchgate audit rules.json newer.csv ...` and `Gate.audit(batches, refs)`: which rules break, or are a little over
  their history, on clean later batches, so a seasonal rule can be dropped before it raises a false alarm. It changes
  nothing.
- `Gate.fit(..., min_hold=0.8)` and `batchgate fit --min-hold 0.8`. It lowers the limit a rule must meet in every past
  batch from 98% to the share given. It widens sums, products, date orders, date = batch day, no duplicated rows, no
  date after the batch day, no repeated values, never negative, and reference rules that held on 95% to 98%. Number
  orders, zero-when, never-empty and determines rules are proposed only at about 99% of history as a whole, and that
  stays. A sum or product is searched on a sample of history, so one right at the limit may or may not be found.
- `not_after_day` (`add=["not_after_day"]`): no date after the batch's own day, for feeds with late rows.

Measured (on data seen before, so not a clean test): on 3,264 batches of four public data sets a new 0.6.0 fit gives
the verdict 0.5.0 gave on 3,253. The same clean batches are blocked; eleven faulty batches are no longer blocked, ten
of them with a drift z between 6 and 8. In a batch with more rows than usual the drift log sees new values only when
the count of different values grew faster than the rows. The README has the numbers.

Known limits
- A rules file from before 0.6.0 still stops with an error on a nullable `Float64` column holding infinite values, as
  it did. A new fit does not.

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
