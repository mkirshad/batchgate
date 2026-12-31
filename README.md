# batchgate

[![PyPI](https://img.shields.io/pypi/v/batchgate)](https://pypi.org/project/batchgate/)
[![tests](https://github.com/mkirshad/batchgate/actions/workflows/tests.yml/badge.svg)](https://github.com/mkirshad/batchgate/actions/workflows/tests.yml)

**Block bad data batches on broken rules, not on ordinary change.**

Built by [IrshadOS](https://IrshadOS.com/) · project page: [IrshadOS.com/open-source/batchgate](https://IrshadOS.com/open-source/batchgate/)

Daily data loads go wrong in quiet ways: a part of a total is dropped, codes fall outside the lookup table, a sign
flips, rows arrive twice, yesterday's file is delivered again. Drift monitors catch some of this, but they also fire
on every holiday, weekend and busy day, so teams learn to ignore them.

batchgate learns rules that held in **every** past batch (for example `total = net + tax + shipping`,
`store in stores table`, `tax = 0 when exempt = 1`, `each store has one region`), freezes them in a file, and blocks
a new batch only when one of those rules breaks. Ordinary drift is logged; only extreme drift blocks on its own.
Every alarm says which rule broke and on how many rows, and those rows can be written to a file.

```
BLOCK: 1 rule(s) clearly broken
  clear  total = net + tax + shipping  (36 rows, 9.00%; history at most 0.00%)
  drift: largest z 3.7 on tax.distinct
```

The rest is in three pages:
[reference](https://github.com/mkirshad/batchgate/blob/main/docs/reference.md) (every command, option and field),
[results](https://github.com/mkirshad/batchgate/blob/main/docs/results.md) (every measurement, the bad ones too) and
[stability](https://github.com/mkirshad/batchgate/blob/main/docs/stability.md) (what 1.0 promises to keep).

## Install

```bash
pip install batchgate              # needs pandas and numpy
pip install "batchgate[parquet]"   # also reads .parquet files
pip install "batchgate[sql]"       # also reads from a database (SQLAlchemy)
```

## Use

From the command line:

```bash
# learn from history (one batch per day of a date column, or one file per batch)
batchgate fit history.parquet --split-by order_date -o rules.json --ref stores=stores.csv:store_id
batchgate show rules.json          # numbered list of the rules
batchgate drop rules.json 12       # remove a rule you do not want

# check today's batch: exit code 0 = pass, 1 = block, 2 = the check could not run
batchgate check today.csv -r rules.json --ref stores=stores.csv:store_id --day 2024-04-01 --previous yesterday.csv

# the same, and write the rows that broke a rule to a file
batchgate check today.csv -r rules.json --ref stores=stores.csv:store_id --day 2024-04-01 --bad-rows bad-rows.csv
```

`--bad-rows` writes the broken rows (at most 10,000) with their row number and the rules each one broke. **The file
holds real rows of your batch**: keep it only where that data may go. When the path is another file of the run,
`--bad-rows` ends the check with exit code 2 and no verdict.

`fit` takes one file per batch (a pattern such as `"past/*.csv"` is expanded, oldest name first), or one file with
`--split-by`. CSV files written another way are read with `--sep ";"`, `--decimal ","` and `--encoding latin-1`.
`--day` may carry a time: only the date counts. `batchgate --version` prints the version.

From Python:

```python
from batchgate import Gate

gate = Gate.fit(past_batches, refs={"stores": set(store_ids)})   # list of (day, DataFrame), oldest first
gate.save("rules.json")                                          # frozen: never re-learned from checked batches

verdict = Gate.load("rules.json").check(today_df, day=today, refs={"stores": set(store_ids)},
                                        previous=yesterday_df)   # optional: catches the same file sent again
if verdict.block:
    raise RuntimeError(str(verdict))
```

Use at least 5 past batches; 30 or more, covering the seasons you will check, is better. Learning takes a minute or
two on tables with a few dozen columns and 100,000 rows per batch; checking a batch takes under a second.

`fit` says how it read each column. Whole numbers are read as codes or keys, so amounts in whole rupees or cents
take part in no sum rule until you name them: `Gate.fit(..., kinds={"amount": "numeric"})` or `--numeric amount`.

## Try it: a week of nightly files

The [examples](https://github.com/mkirshad/batchgate/tree/main/examples) make 30 days of invoices and then one week
of nightly files, some of them faulty. The data is made up; each fault is a mistake that happens in real pipelines.

```bash
python make_demo_data.py && python make_week.py
batchgate fit demo/history.csv --split-by invoice_time -o demo/rules.json --ref stores=demo/stores.csv:store_id
batchgate check demo/week/2024-04-01.csv -r demo/rules.json --ref stores=demo/stores.csv:store_id --day 2024-04-01
```

| Night | What is in the file | Verdict |
|---|---|---|
| 31 March | a clean day | PASS |
| 1 April | the tax of one invoice in ten is 0, the total still includes it | BLOCK: `total = net + tax + shipping` |
| 2 April | a clean day | PASS |
| 3 April | the file of 2 April delivered again (`--previous`) | BLOCK: rows already seen |
| 4 April | one invoice in twenty from a store that is not in the table | BLOCK: `store in stores` |
| 5 April | every amount in cents instead of dollars | BLOCK: extreme drift |
| 6 April | store 117 sent nothing: its rows are missing | PASS: this one is missed |

The last night is there on purpose. A store with ten rows a day is under what `presence` holds, so its absence
passes; `--add absent_values` (experimental) blocks it. A region or a channel going missing is caught by default.

## In a pipeline

**A report file.** `batchgate check ... --report out.json --report out.md` writes the verdict as JSON (for logs and
tickets) and as Markdown (for a GitHub job summary). When the check could not run, the report says why.

**A log of verdicts.** `batchgate check ... --log verdicts.jsonl` adds one line per check to a file, also when the
check could not run. `batchgate log verdicts.jsonl` shows the last checks and how often each rule was broken or
noted. The log holds no row of the batch, but it does hold column names and the values that stand in a rule.

**The GitHub Action.**

```yaml
- uses: mkirshad/batchgate@v1.0.0
  with:
    file: data/incoming/invoices.csv
    rules: data/rules/invoices.json
    refs: |
      stores=data/stores.csv:store_id
```

The step fails when the batch is blocked or the check could not run, adds the report to the job summary and sets the
output `verdict` (`pass`, `block` or `error`). `@v1` in place of `@v1.0.0` follows the newest 1.x.

**A database.** With `pip install "batchgate[sql]"`:

```bash
export DB_URL="postgresql://user:password@host/shop"       # the connection string stays in the environment
batchgate fit   --sql "select * from invoices where invoice_time < '2024-04-01'" --db-env DB_URL --split-by invoice_time -o rules.json
batchgate check --sql "select * from staging_invoices" --db-env DB_URL -r rules.json --day 2024-04-01
```

The connection string is never printed or written to a report. Give batchgate a database user that can only read.

**Examples.** The [examples](https://github.com/mkirshad/batchgate/tree/main/examples) also hold a check before a
load in Python, an Airflow DAG, a nightly script and a GitHub workflow.

## When to fit again

The rules and the drift log are frozen when you fit: checked batches never change them. Amounts move over time and a
rule can stop being true, so fit again on recent history every month or two, when volumes change, or when you add a
column. When a batch is more than 90 days later than the last day the rules were learned from, `check` says so in a
note. A batch with more rows than any past batch gets a note, and growth alone is not judged as drift; fewer rows
are. Keep the old rules file until the new one has passed a few days of clean batches.

`batchgate audit rules.json newer.csv --split-by order_date` (experimental) lists the rules that broke on newer
batches you know to be clean, and how to drop them. It changes nothing.

## Rules it looks for

| Kind | Example |
|---|---|
| `sum` (also per group of a small code column) | `total = net + tax + shipping when vendor = 2` |
| `reference` | `store in stores` |
| `domain` | `payment_type in its 6 known values` |
| `order` | `pickup_time <= dropoff_time`, `taxi_in <= elapsed_time` |
| `zero_when` | `tip = 0 when payment_type = 3` |
| `not_null` | `order_id never empty` |
| `batch_day` | `date(order_time) = batch day` |
| `unique` | `order_id has no repeated values` |
| `no_duplicate_rows` | `no fully duplicated rows` |
| `determines` | `each store has one region` |
| `constant` (an amount column that held one value in all of history) | `rate is always 0.175` |
| `product` (off, experimental; also per group of a small code column) | `amount = qty x price`, `liters = 0.001 x qty x ml` |
| `non_negative` (off, experimental; inside one group it is a note) | `price never negative`, `amount never negative when kind=sale` |

A rule is kept only if it held in at least 98% of rows of every past batch; its tolerance is the worst rate seen in
history. A batch is blocked if a rule breaks clearly (above 3x its tolerance and at least 1 point more), or slightly
while drift is unusual, or if drift alone is extreme (z > 8). It is also blocked if it is empty, if a column the
rules read is missing, or if a column no longer holds its type. These thresholds are fixed, not tuned per dataset.
A rule broken on only a few rows, under the limit of a slight break, is listed as a note and never blocks.

## Checks beside the rules

Some faults break no rule. Three checks for them are on by default; the others are experimental.

| Check | Default | What it catches |
|---|---|---|
| `completeness_all` | on | The drift log also watches how full every other column is (text, dates, keys), so a free-text or key column cannot be emptied unseen. |
| `resend_hash` | on | A batch whose rows, dates left out, were already delivered: yesterday's file sent again with today's date. Give the batch accepted before this one as `previous=` (`--previous`). |
| `presence` | on since 0.8.0 | A value that had 20 rows or more on most past days (a region, a carrier, a large store) is gone, or has fallen to under a third of its smallest past share of rows. Smaller falls are notes and never block. In a batch so small that the value is due under 20 rows, the fall is a note too. |
| `absent_values` | off, experimental | More of the values that were in every past batch are absent than history ever showed. It also sees a value with few rows a day; on such data it blocked clean batches, where a value misses a day by chance. |
| `unit_signature` | off, experimental | A number column, or one group of it, moved by one common factor close to a unit-conversion constant (1.609, 2.54, 1000 ...). |
| `row_count` | off, experimental | Far fewer or far more rows than usual, against past batches of the same weekday: a Monday with a Sunday's rows. |
| `not_after_day` | off, experimental | A rule kind: dates after the batch's own day, in feeds with late rows where "date = batch day" does not hold. |

Controls:

- `--skip presence,resend_hash` (`skip=[...]`) leaves default checks out; `--skip order,unique` leaves rule kinds out.
- `--add absent_values,row_count` (`add=[...]`) switches experimental checks on, `--add product,non_negative` rule kinds.
- `batchgate drop rules.json 12` (`gate.drop(12)`) removes one rule.
- `batchgate drop rules.json --value store=117` (`gate.drop_value("store", 117)`) lets one value go from `presence`
  without a new fit, for a store that has closed. `batchgate show rules.json --values` lists what it holds.
- `--numeric qty,units` (`kinds={"qty": "numeric"}`) lets whole-number amount columns take part in sum and order rules.
- `batchgate check --rules-only` (`drift_block=None`) never blocks on drift alone.
- `--min-hold 0.8` (experimental) keeps sums, date rules and a few other kinds that held on at least 80% of rows.

## How well it works

One test was planned in writing and run once on data not seen before: City of Chicago taxi trips, January to June
2024, on 0.7.0. The default fit blocked 2 of 91 clean days (2.2%) and caught 558 of 720 faulty batches (77.5%) of
twelve usual kinds of fault. With `presence` it also caught the most frequent company going missing, on 30 of 30
days against 1 of 30. On the three data sets the library was built on, so not a clean test, it catches 83.3%, 89.9%
and 95.8% of the same faults, with 8, 0 and 4 of 91 clean days blocked. That is one data set not seen before:
expect less on your data. The
[results](https://github.com/mkirshad/batchgate/blob/main/docs/results.md) have every number, with what each
experimental part missed.

> This site provides applications using data that has been modified for use from its original source,
> www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the
> content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this
> site is subject to change at any time. It is understood that the data provided at this site is being used at one’s
> own risk.

**Where it is weak.** Faults that keep every rule true are left to the drift log: a unit change on a column with no
rule, a group that loses part of its rows, a value with few rows a day that sends nothing (a small store). Rows that
are simply missing are seen only when the batch is small against all of history, so a Monday with a Sunday's rows
passes. Data whose rules are only nearly true gives fewer rules. Rules learned in winter can break in summer: learn
from history that covers the seasons you will check. On most clean days a verdict carries a note or two; notes never
block.

## Stability

1.0 is the stable version: the code of 0.8.0, the last version that changed anything. Until 2.0 the rules files,
the Python names, the commands, the exit codes, the fields of the reports and the inputs of the Action stay as they
are; what is marked experimental may change. The full text:
[stability](https://github.com/mkirshad/batchgate/blob/main/docs/stability.md).

## Reporting a problem

batchgate runs on your machine and sends nothing anywhere, so a problem reaches us only if you report it. Please
open an issue at https://github.com/mkirshad/batchgate/issues and include the output of:

```bash
batchgate info rules.json     # versions, and counts from the rules file: no column names, no values
```

The rules file itself does hold real values (allowed codes, key-to-value pairs, column names): share it only where
your data may go.

## Similar tools

batchgate is not the first tool to learn data rules. Look at these first if they fit your stack better:

| Tool | What it does | How batchgate differs |
|---|---|---|
| [Desbordante](https://github.com/Desbordante/desbordante-core) | A fast data profiler that discovers functional dependencies, denial constraints, algebraic constraints and more from a table. Its discovery is far broader than batchgate's. | A profiler rather than a gate: batchgate learns from a history of batches, freezes the rules and gives a pass or block for each new batch. |
| [Deequ](https://github.com/awslabs/deequ) / [PyDeequ](https://github.com/awslabs/python-deequ) | Data quality checks on Spark, with constraint suggestion and metric anomaly detection over dataset versions. | batchgate runs on plain pandas without Spark, and its learned rules are row-level relations between columns (sums, lookups, order). |
| [Databricks DQX](https://databrickslabs.github.io/dqx/) | Profiles data on Databricks and generates rule candidates such as not-null and allowed-values checks. | No Databricks needed; rules across columns. |
| [Great Expectations](https://github.com/great-expectations/great_expectations), [Soda Core](https://github.com/sodadata/soda-core), [pandera](https://github.com/unionai-oss/pandera) | Mature validators where you declare the rules, including rules across columns. | batchgate finds the rules for you. A rule it finds can then be written into one of these tools. |

If you already run one of these, batchgate can still be useful as a rule finder: `batchgate fit` then `batchgate show`
lists rules worth declaring there.

## Related work

batchgate combines known ideas; it does not claim a new method. That includes the checks beside the rules.

- Fariha, Tiwari, Radhakrishna, Gulwani, Meliou. *Conformance Constraint Discovery: Measuring Trust in Data-Driven
  Systems.* SIGMOD 2021. Learned linear constraints among numeric columns, including per-partition constraints; the
  basis of the sum rules here.
- Tu, He, Cui, et al. *Auto-Validate by-History: Auto-Program Data Quality Constraints to Validate Recurring Data
  Pipelines.* KDD 2023. Automatic, history-based constraints with a target false-positive rate for recurring
  pipelines (column statistics rather than row rules).
- Schelter et al. *Automating Large-Scale Data Quality Verification.* VLDB 2018 (Amazon Deequ). Breck et al. *Data
  Validation for Machine Learning.* MLSys 2019 (TensorFlow Data Validation).
- Functional-dependency and denial-constraint discovery (TANE, 1999; Hydra, PVLDB 2017; DCFinder, PVLDB 2019) for
  the lookup and order rules.
- The framing, block on damage rather than on difference, comes from danger theory in artificial immune systems
  (Matzinger 1994; Aickelin and Cayzer 2002).
- `resend_hash`: row hashes to recognise data already loaded are standard practice, for example the hashdiff of
  Data Vault 2.0; Shukla, [*How we handled a vendor retry that loaded twice in
  Snowflake*](https://www.sqlservercentral.com/articles/how-we-handled-a-vendor-retry-that-loaded-twice-in-snowflake)
  (SQLServerCentral, 2026) fingerprints whole files the same way. Leaving the date columns out is the only detail
  added here.
- `completeness_all`: Deequ's column profiler and TensorFlow Data Validation already report missing values for each
  column.
- `presence` and `absent_values`: Bylois, Neven, Vansummeren. *Stable Conditional Metrics for Data Ingestion
  Validation.* ADBIS 2023 (metrics per value of a column, compared with their own history); the
  `dimension_anomalies` test of the
  [Elementary](https://docs.elementary-data.com/data-tests/anomaly-detection-tests/dimension-anomalies) dbt package.
- `unit_signature`: unit inconsistencies as a class of fault are described in Khaki, *Progressive Cleaning and Mining
  of Uncertain Smart Water Meter Data*, 2020 ([arXiv 2002.02552](https://arxiv.org/abs/2002.02552)).

## About

batchgate is written and maintained by Muhammad Kashif Irshad at [IrshadOS](https://IrshadOS.com/), which builds data
pipelines, AI integrations and SaaS. Project page with examples and results:
https://IrshadOS.com/open-source/batchgate/

## License

MIT
