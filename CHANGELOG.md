# Changelog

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
