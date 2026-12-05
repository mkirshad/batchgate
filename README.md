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
Every alarm says which rule broke and on what share of rows.

```
BLOCK: 1 rule(s) clearly broken
  clear  total = net + tax + shipping  (10.12% of rows, history at most 0.00%)
  drift: largest z 2.1 on tax.mean
```

## Install

```bash
pip install batchgate              # needs pandas and numpy
pip install "batchgate[parquet]"   # also reads .parquet files
```

## Use

From the command line:

```bash
# learn from history (one batch per day of a date column, or one file per batch)
batchgate fit history.parquet --split-by order_date -o rules.json --ref stores=stores.csv:store_id
batchgate show rules.json          # numbered list of the rules
batchgate drop rules.json 12       # remove a rule you do not want

# check today's batch: exit code 1 = block, 0 = pass
batchgate check today.csv -r rules.json --ref stores=stores.csv:store_id --day 2024-04-01
```

From Python:

```python
from batchgate import Gate

gate = Gate.fit(past_batches, refs={"stores": set(store_ids)})   # list of (day, DataFrame), oldest first
gate.save("rules.json")                                          # frozen: never re-learned from checked batches

verdict = Gate.load("rules.json").check(today_df, day=today, refs={"stores": set(store_ids)})
if verdict.block:
    raise RuntimeError(str(verdict))
```

Use at least 5 past batches; 30 or more, covering the seasons you will check, is better. Learning takes a minute or
two on tables with a few dozen columns and 100,000 rows per batch; checking a batch takes well under a second.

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

A rule is kept only if it held in at least 98% of rows of every past batch; its tolerance is the worst rate seen in
history. A batch is blocked if a rule breaks clearly (above 3x its tolerance and at least 1 point more), or slightly
while drift is unusual, or if drift alone is extreme (z > 8). It is also blocked if it is empty, if a column the rules
read is missing, or if a column no longer holds its type (text where numbers were). These thresholds are fixed, not
tuned per dataset.

Controls:

- `Gate.fit(..., skip=["order"])` or `batchgate fit --skip order,unique` leaves rule kinds out.
- `gate.drop(12)` or `batchgate drop rules.json 12` removes single rules.
- `Gate.fit(..., kinds={"qty": "numeric"})` or `--numeric qty,units` lets whole-number amount columns take part in
  sum and order rules (whole numbers are read as codes or keys by default).
- `Gate.fit(..., drift_block=None)` or `batchgate check --rules-only` never blocks on drift alone.

## How well it works

Three public datasets, January to March 2024 as history and every day of April to June 2024 as test, with 12 kinds of
fault injected into 30 test days at 10% and 100% of rows (720 bad batches and 91 clean ones per dataset). Each cell
is *false alarms on clean batches / faults caught*.

| Dataset | batchgate 0.2 | batchgate 0.2, rules only | Drift monitor, usual setting (k=3) | Drift monitor, threshold picked on the test |
|---|---|---|---|---|
| NYC yellow taxi trips (about 122,000 rows a day) | 8.8% / 83.9% | 2.2% / 75.8% | 75.8% / 90.3% | 2.2% / 31.1% |
| US airline on-time flights (about 20,000 a day) | 0.0% / 82.2% | 0.0% / 69.6% | 54.9% / 78.6% | 0.0% / 37.5% |
| US EIA-930 power grid, hourly (about 1,500 a day) | 4.4% / 95.8% | 4.4% / 71.7% | 74.7% / 89.0% | 0.0% / 54.2% |

How to read this honestly:

- The drift monitor is a re-implementation in the style of Deequ's anomaly checks, not Deequ itself.
- batchgate was built and improved on these three datasets. Version 0.1 was tested on the grid data before that data
  had been looked at (3.3% / 87.8%); version 0.2 fixes and adds rules after seeing all three, so its numbers are not a
  clean test. Expect less on your data.
- On the taxi data 6 of the 8 false alarms come from the extreme-drift block (a few very large fares on a day), not
  from rules. `--rules-only` avoids them at the cost of some recall.

**Where it is weak.** Faults that keep every rule true are left to the drift log: a unit change on a column with no
rule, rows that are simply missing, a column emptied that already had gaps. Data whose rules are only nearly true
gives fewer rules (the grid's generation-by-fuel sum holds on 82% of rows). Rules learned in winter can break in
summer (all grid false alarms are of this kind): learn from history that covers the seasons you will check, and drop
rules that turn out to be seasonal. Order rules between unrelated columns (`delay <= distance`) are harmless noise;
`--skip order` removes them.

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

batchgate combines known ideas; it does not claim a new method.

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

## About

batchgate is written and maintained by Muhammad Kashif Irshad at [IrshadOS](https://IrshadOS.com/), which builds data
pipelines, AI integrations and SaaS. Project page with examples and results:
https://IrshadOS.com/open-source/batchgate/

## License

MIT
