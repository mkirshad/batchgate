# Changelog

## 0.3.1 (not yet released)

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
