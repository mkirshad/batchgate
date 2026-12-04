# batchgate

**Block bad data batches on broken rules, not on ordinary change.**

Daily data loads go wrong in quiet ways: a part of a total is dropped, codes fall outside the lookup table, a sign
flips, yesterday's file is delivered again. Drift monitors catch some of this, but they also fire on every holiday,
weekend and busy day, so teams learn to ignore them.

batchgate learns rules that held in **every** past batch (for example `total = net + tax + shipping`,
`store in stores table`, `tax = 0 when exempt = 1`), freezes them, and blocks a new batch only when one of those
rules breaks. Ordinary drift is logged; only extreme drift blocks on its own. Every alarm says which rule broke and on
what share of rows.

```
BLOCK: 1 rule(s) clearly broken
  clear  total = net + tax + shipping  (10.12% of rows, history at most 0.00%)
  drift: largest z 2.1 on tax.mean
```

## Install

```bash
pip install git+https://github.com/mkirshad/batchgate        # pandas + numpy; add [parquet] for .parquet files
```

## Use

From the command line:

```bash
# learn from history (one batch per day of a date column, or one file per batch)
batchgate fit history.parquet --split-by order_date -o rules.json --ref stores=stores.csv:store_id
batchgate show rules.json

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

## Rules it looks for

| Kind | Example |
|---|---|
| sum (also per group of a small code column) | `total = net + tax + shipping when vendor = 2` |
| reference | `store in stores` |
| domain | `payment_type in its 6 known values` |
| order | `pickup_time <= dropoff_time`, `taxi_in <= elapsed_time` |
| zero when | `tip = 0 when payment_type = 3` |
| not null | `order_id never empty` |
| batch day | `date(order_time) = batch day` |

A rule is kept only if it held in at least 98% of rows of every past batch; its tolerance is the worst rate seen in
history. A batch is blocked if a rule breaks clearly (above 3x its tolerance and at least 1 point more), or slightly
while drift is unusual, or if drift alone is extreme (z > 8). These thresholds are fixed, not tuned per dataset.

## How well it works

Tested on three public datasets, January to March 2024 as history and every day of April to June 2024 as test, with
12 kinds of fault injected into 30 test days at 10% and 100% of rows (720 bad batches, 91 clean per dataset).

| Dataset | batchgate: false alarms / faults caught | Drift monitor at usual setting (k=3) | Drift monitor tuned on the test itself |
|---|---|---|---|
| NYC yellow taxi trips | 8.8% / 78.6% | 75.8% / 90.3% | 2.2% / 31.1% |
| US airline on-time flights | 0.0% / 78.1% | 54.9% / 78.6% | 0.0% / 37.5% |
| US EIA-930 power grid (unseen while building) | 3.3% / 87.8% | 74.7% / 89.0% | 0.0% / 54.2% |

The drift monitor here is a re-implementation in the style of Deequ's anomaly checks, not Deequ itself. The miner was
improved after the taxi and airline runs; only the grid run is a clean test.

**Where it is weak.** Faults that keep every rule true (a unit change on a column with no rule, missing or duplicated
rows, a swapped code with no dependent column) are left to the drift log. Data whose rules are only nearly true (the
grid's generation-by-fuel sum holds on 82% of rows) gives fewer rules. Rules learned in winter can break in summer:
learn from history that covers the seasons you will check.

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
- Denial-constraint discovery (Hydra, PVLDB 2017; DCFinder, PVLDB 2019) for order rules mined from data.
- The framing, block on damage rather than on difference, comes from danger theory in artificial immune systems
  (Matzinger 1994; Aickelin and Cayzer 2002).

## License

MIT
