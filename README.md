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
holds real rows of your batch**: keep it only where that data may go. In Python: `gate.bad_rows(df, day, refs)`. With
`--bad-rows` the check ends with exit code 2 and no verdict when the path is another file of the run, or when the
batch already has a column named `batchgate_row` or `batchgate_rules`. A rule broken on only a few rows, under the
limit of a slight break, is listed as a note with its count and never blocks (a never-negative rule inside one group
is noted from the slight limit up only). On data whose rules were a little broken in history, or were learned as true
of all history (one value per key), such a note on a clean batch is ordinary. A note that comes back every day names a
rule that does not quite hold: `batchgate audit` names the rule and `batchgate drop` removes it.

`fit` takes one file per batch (a pattern such as `"past/*.csv"` is expanded, oldest name first), or one file with
`--split-by`. CSV files written with another separator, decimal mark or encoding are read with `--sep ";"` (or
`--sep tab`), `--decimal ","` and `--encoding latin-1`; `.tsv` files are read with tabs. `--day` may carry a time,
as a scheduler gives it: only the date counts. `batchgate --version` prints the version.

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

Use at least 5 past batches; 30 or more, covering the seasons you will check, is better (`fit` warns under 10:
drift is noisy with so few). Learning takes a minute or two on tables with a few dozen columns and 100,000 rows per
batch; checking a batch takes under a second.

`fit` says how it read each column (here on the demo data of [`examples/`](examples/)):

```
$ batchgate fit demo/history.csv --split-by invoice_time -o demo/rules.json --ref stores=demo/stores.csv:store_id
25 rules learned from 30 batches -> demo/rules.json
amounts: net, tax, shipping, total
codes:   store, region, channel, exempt
keys:    invoice_id
dates:   invoice_time
whole numbers read as codes or keys, not amounts: invoice_id, store, exempt. If some are amounts, fit again with kinds={"name": "numeric"} (command line: --numeric name)
```

Whole numbers are read as codes or keys, so amounts in whole rupees or cents take part in no sum rule until you name
them: `Gate.fit(..., kinds={"amount": "numeric"})` or `--numeric amount`. `gate.kinds` and `gate.describe_columns()`
give the same in Python.

## In a pipeline

**A report file.** `batchgate check ... --report out.json --report out.md` writes the verdict as JSON (for logs and
tickets) and as Markdown (for a GitHub job summary). When the check could not run, the report says why. A report
path that is the batch, the rules file, a `--ref` file or the `--previous` file is refused (exit code 2). In Python,
`verdict.to_dict()` gives the same JSON.

**A log of verdicts.** `batchgate check ... --log verdicts.jsonl` adds one line per check to a file, also when the check
could not run. `batchgate log` shows what the file holds:

```
$ batchgate log verdicts.jsonl --last 3
verdicts.jsonl: the last 3 of 12 checks: 1 passed, 1 blocked, 1 could not run
last 3 checks:
  2026-12-10T06:00:00Z  no day      ERROR  [Errno 2] No such file or directory: 'in/2024-02-10.csv'
  2026-12-11T06:00:00Z  2024-02-11  BLOCK  1 rule(s) clearly broken
  2026-12-12T06:00:00Z  2024-02-12  PASS
rules broken or noted:
  total = net + tax + shipping    broken in 1 check (clear 1, slight 0)
```

A rule that is broken or noted on many checks may no longer hold: see "When to fit again". The log is only shown, it
changes no verdict. It holds no row of the batch, but it does hold what the verdict prints: column names, and the
values that stand in a rule (`vendor = 2`). The line of a check that could not run holds the message that was printed,
which may name a full path or quote the database's answer with the query. Checks that finish at the same moment may
write to one log: each gets its line. The log's name must end in `.jsonl` and may not be a file the check reads;
otherwise the check does not run (exit code 2). A log that cannot be written gives a warning; the verdict and
the exit code stay as they are.
Other tools keep such a history too, among them Great Expectations, Elementary and Soda.

**The GitHub Action.**

```yaml
- uses: mkirshad/batchgate@v0.7.0
  with:
    file: data/incoming/invoices.csv
    rules: data/rules/invoices.json
    refs: |
      stores=data/stores.csv:store_id
```

The step fails when the batch is blocked or the check could not run, adds the report to the job summary and sets the
output `verdict` (`pass`, `block` or `error`). Other inputs: `day`, `previous`, `rules-only`, `report`,
`python-version`.

**A database.** With `pip install "batchgate[sql]"`:

```bash
export DB_URL="postgresql://user:password@host/shop"       # the connection string stays in the environment
batchgate fit   --sql "select * from invoices where invoice_time < '2024-04-01'" --db-env DB_URL --split-by invoice_time -o rules.json
batchgate check --sql "select * from staging_invoices" --db-env DB_URL -r rules.json --day 2024-04-01 \
                --previous-sql "select * from invoices where invoice_time >= '2024-03-31'"
```

`--db-env` names the environment variable; the connection string is never printed or written to a report. NUMERIC
columns are read as numbers. The query is run as you typed it, inside a transaction that is rolled back; still, give
batchgate a database user that can only read.

**Examples.** [`examples/`](examples/) has a demo (`make_demo_data.py`), a check before a load in Python, an Airflow
DAG, a nightly script that tells a blocked batch (exit 1) from a check that could not run (exit 2), and a GitHub
workflow.

## When to fit again

The rules and the drift log are frozen when you fit: checked batches never change them. A batch with more rows than
any past batch gets a note ("more rows than any past batch"). Growth is not judged as drift: a row count above the
mean of history is left alone, and a count of different values above its mean is then judged as if the batch had the
usual number of rows. Fewer rows still count as drift. The row count and the counts of different values are judged
with a spread of at least 1% of their mean, so on a feed with a steady number of rows a batch a few percent short is
unusual and one about 8% short is blocked (with 29 or more past batches; with fewer the limits are wider). A batch
that grows and also shifts its amounts can still drift: amounts move over time (prices rise), and a rule can stop
being true. Fit again on recent history every month or two, when volumes change, or when you add a column. When a
batch is more than 90 days later than the last day the rules were learned from, `check` says so in a note. Keep the
old rules file until the new one has passed a few days of clean batches.

Before trusting old rules, ask which of them break on newer batches you know to be clean (experimental):

```bash
batchgate audit rules.json newer.csv --split-by order_date --ref stores=stores.csv:store_id
```

`batchgate audit` lists each rule that broke or was noted for being a little over its history, on how many batches and
on what share of rows, and how to drop it. It changes nothing. In Python: `gate.audit(newer_batches, refs)`. On the
one data set it was tested on unseen (see "How well it works") it found no rule to drop, so what it gains is not shown.

A rules file written by an earlier version keeps the verdicts that version gave: the drift log's new way of judging
comes with a new fit.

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
| `constant` (an amount column that held one value in all of history, at least 30 times in every batch) | `rate is always 0.175` |
| `product` (off, experimental; also per group of a small code column) | `amount = qty x price`, `liters = 0.001 x qty x ml` |
| `non_negative` (off, experimental; inside one group it is a note) | `price never negative`, `amount never negative when kind=sale` |

A rule is kept only if it held in at least 98% of rows of every past batch; its tolerance is the worst rate seen in
history. A batch is blocked if a rule breaks clearly (above 3x its tolerance and at least 1 point more), or slightly
while drift is unusual, or if drift alone is extreme (z > 8; the limits are wider when history has under 29 batches).
It is also blocked if it is empty, if a column the rules read is missing, or if a column no longer holds its type (text
where numbers were). These thresholds are fixed, not tuned per dataset.

### Two experimental kinds (0.5)

`Gate.fit(..., add=["product", "non_negative"])` or `--add product,non_negative` switches them on. Without them
nothing changes: the same rules, the same verdicts, the same rules file.

- `product`: one amount column is the product of two other number columns, with a fixed number when there is one
  (`gross = 1.17 x qty x price`). A return (a negative quantity and a negative amount) does not break it, and a line
  with an empty quantity (a fee or a settlement) is left out. When it holds only for some groups, it is learned for
  those groups (`amount = qty x price when kind=sale`). A factor that is one value on nearly every line, or that
  hardly moves (a county number), takes part in no product; the same holds inside a group. The amount must equal
  the product within one cent, so amounts rounded to whole units give no rule. On a table with more than 40 number
  columns an amount is tried only with the 40 columns nearest to it in size, so a product can be missed there.
- `non_negative`: an amount column that is never negative, or negative on a small share of lines in every past batch
  (that share is then its tolerance). Zero and empty are not negative. A whole-number column is read as a code or a
  key and gets no never-negative rule unless you name it with `--numeric name`. For a column that does have
  negatives, the rule is also learned inside the groups of one code column that never had one (`amount never
  negative when kind=sale`). A break inside a group is a note and never blocks.
- A rules file that 0.5.0 wrote with them is format 4. Every new fit since 0.6.0 is format 5, which 0.5.0 refuses.

Measured on four public datasets we had already worked on, so not a clean test (history January to March 2024,
the clean days of April to June 2024):

| Dataset | Learned | Clean days blocked, without and with them |
|---|---|---|
| NYC yellow taxi | no product, 18 never-negative | 8 and 8 of 91 |
| US airline on-time | no product, 15 never-negative | 0 and 0 of 91 |
| US EIA-930 power grid | no product, 26 never-negative | 4 and 5 of 91 |
| Iowa liquor sales | `VolumeLiters = 0.001 x BottleVolumeMl x BottlesSold`, 4 never-negative | 4 and 4 of 79 |

- On the Iowa data, a quantity raised by 1 and the volume left as it was blocked 1 of 30 days without the product
  rule and 30 of 30 with it.
- The extra blocked day on the power grid data came from `DemandForecast never negative`, a slight break on a day of
  unusual drift. On the same data three rules inside groups gave notes on clean days, one of them on 47 of 91 days.
- A flipped sign was already blocked by the other rules and the drift log; the never-negative rule adds its name to
  the alarm.
- `fit` took 7% to 36% longer with them on, on these four datasets. Checking a batch took no longer.
- On data not seen before (Chicago taxi trips, see "How well it works") no product was learned and 9 never-negative
  rules were. They blocked no clean day more, and the flipped sign was already blocked on 60 of 60 batches without them.

## Checks beside the rules

Some faults break no rule. Two checks for them are on by default since 0.3; the others are experimental.

| Check | Default | What it catches |
|---|---|---|
| `completeness_all` | on | The drift log also watches how full every other column is (text, dates, keys), so a free-text or key column cannot be emptied unseen. |
| `resend_hash` | on | A batch whose rows, dates left out, were already delivered: yesterday's file sent again with today's date, or an old batch sent again. Give the batch accepted before this one as `previous=` (`--previous`) to catch the first case. |
| `presence` | off, experimental | A value that is in every usual past batch (a region, a carrier) is gone, or has fallen to under a third of its smallest past share. Smaller falls are listed as notes and never block. |
| `unit_signature` | off, experimental | A number column, or one group of it, moved by one common factor close to a unit-conversion constant (1.609, 2.54, 1000 ...). The alarm names the constant. |
| `row_count` | off, experimental | Far fewer or far more rows than usual, against past batches of the same weekday when there are at least 4 of them, else against all: a Monday with a Sunday's rows. A count just outside history is a note. |
| `not_after_day` | off, experimental | Dates after the batch's own day, in feeds with late rows where "date = batch day" does not hold. It is a kind of rule (`date(event_time) <= batch day`), learned for time columns without that stronger rule, and is checked only when the day is given. |

```
BLOCK: 1 rule(s) clearly broken
  clear  100% of rows already seen in the previous batch (dates left out)  (100.00% of rows, history at most 0.00%)  [resend_hash]
  drift: largest z 2.3 on tax.mean
```

- `Gate.fit(..., skip=["resend_hash"])` or `--skip resend_hash,completeness_all` leaves a default check out.
- `Gate.fit(..., add=["presence", "row_count"])` or `--add presence,row_count,not_after_day` switches the experimental
  ones on. They have one test on data not seen before (see "How well it works"): none of them blocked a clean day
  more, `presence` met its gain mark, `row_count` and `unit_signature` did not, and `not_after_day` learned no rule there.
  One data set is little, so treat their alarms as hints. `unit_signature` does not watch columns that swing with the
  season, and it makes checking slower on tables with large group columns.
- `Gate.fit(..., min_hold=0.8)` or `--min-hold 0.8` (experimental). It lowers the limit a rule must meet in every past
  batch from 98% to the share given; the rule's tolerance is still its worst past rate. It widens sums, products, date
  orders, date = batch day, no date after the batch day, no repeated values, no duplicated rows, never negative, and
  reference rules that held on 95% to 98%. Number orders, zero-when, never-empty and determines rules are proposed
  only at about 99% of history as a whole, and that stays. A sum or product is searched on a sample of history, so one
  right at the limit may or may not be found. In the test on data not seen before it added one sum rule, and no batch
  changed between pass and block.
- `resend_hash` keeps 1,000 row hashes for each of the last 90 past batches in the rules file (about 16 KB per
  batch). A batch from further back, sent again, is caught only when it is given as `previous=`. It needs date
  columns to be real dates: `fit` warns if a column holds dates as text. If rows normally repeat between batches
  (a third or more), it switches itself off and `fit` says so.
- Rules files written by 0.1 and 0.2 still load; they run without these checks until you fit again.
- Batches are never blocked by notes: a rule broken a little above its history but under the limit of a slight break
  (the five largest are listed, the rest counted), more rows than any past batch, rules more than 90 days old, values a
  little under their past share (`presence`), a never-negative rule broken inside one group, columns the batch has and
  history did not, columns history had and the batch does not (when no broken rule already names them), infinite values
  in number columns.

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

| Dataset | batchgate 0.3 | batchgate 0.2 | batchgate 0.2, rules only | Drift monitor, usual setting (k=3) | Drift monitor, threshold picked on the test |
|---|---|---|---|---|---|
| NYC yellow taxi trips (about 122,000 rows a day) | 8.8% / 83.9% | 8.8% / 83.9% | 2.2% / 75.8% | 75.8% / 90.3% | 2.2% / 31.1% |
| US airline on-time flights (about 20,000 a day) | 0.0% / 90.6% | 0.0% / 82.2% | 0.0% / 69.6% | 54.9% / 78.6% | 0.0% / 37.5% |
| US EIA-930 power grid, hourly (about 1,500 a day) | 4.4% / 95.8% | 4.4% / 95.8% | 4.4% / 71.7% | 74.7% / 89.0% | 0.0% / 54.2% |

On these twelve faults 0.3 differs from 0.2 only on the airline data: its tail-number column, emptied on 10% or
100% of rows, went unseen in 0.2 and is blocked every time by `completeness_all`.

A thirteenth fault, **yesterday's batch delivered again with today's date** (30 test days per dataset), is not in
the table. 0.2 blocked it on 10%, 0% and 10% of days (taxi, airline, grid); 0.3 blocks it on 100% of days on all
three, through `resend_hash`. No clean batch changed its verdict between 0.2 and 0.3, and every faulty batch 0.2
blocked is still blocked.

**0.6.0** was run on the same batches, on the Iowa data (see below), and on batches with half or nine tenths of their
rows missing: 3,264 batches, none of them a clean test. A new 0.6.0 fit gives the verdict 0.5.0 gave on 3,253 of them.
The same clean batches are blocked (8, 0 and 4 of 91; Iowa 4 of 79). Eleven faulty batches are no longer blocked: ten
with a drift z between 6 and 8, just under the limit, and one whose slight rule breaks no longer meet unusual drift (z
4.1 before, 2.6 now). On the table's faults 0.6.0 catches 83.3% (taxi), 89.9% (airline) and 95.8% (grid). That is the
price of two changes to the drift log (see "When to fit again"): a count of different values is judged per usual row
when a batch has more rows than usual, and with a spread of at least 1%. What they buy shows on made-up data only:
with 1.5% more rows a week, 0.5.0 blocked every clean batch from week 9, and 0.6.0 blocked none in 77 weeks.

The small notes of 0.6.0 came on 5 of 91 clean days (grid), 20 of 91 (taxi), 75 of 91 (airline) and 73 of 79 (Iowa).
On the last two it is mostly one rule a day, of the kind "each key has one value": true of all history when it was
learned, and a little broken by later data. `batchgate audit` names such a rule and `batchgate drop` removes it.

### One test on data not seen before (0.7.0)

Nearly every number above comes from data the library was built or tuned on. For 0.7.0 the plan was written down before any
row of a fifth data set was read: the faults, the pass marks, and the rule that the run happens once on the frozen code
and every number is printed, good or bad. The data: City of Chicago, "Taxi Trips (2024-)" from the Chicago Data Portal,
3,163,930 trips, one batch per start day. History is January to March 2024 (91 batches, about 15,300 rows a day), the
test is every day of April to June 2024 (91 clean batches, about 19,500 rows a day). On 30 test days the twelve faults
of the table above were injected at both strengths (720 bad batches), and ten more faulty batches a day, most of them
aimed at the experimental parts (1,020 in all).

| Fit | Clean days blocked | The table's faults caught | All 1,020 faulty batches caught |
|---|---|---|---|
| Default | 2 of 91 (2.2%) | 558 of 720 (77.5%) | 693 (67.9%) |
| Default plus `presence` | 2 of 91 | 558 | 722 (70.8%) |
| Default plus `row_count` | 2 of 91 | 566 (78.6%) | 736 (72.2%) |
| Default plus `unit_signature`, `non_negative`, `not_after_day` or `product`, each alone | 2 of 91 | 558 | 693 |
| Default with `min_hold=0.8`; default after the audit | 2 of 91 | 558 | 693 |
| Default plus all six experimental checks and kinds | 2 of 91 | 566 (78.6%) | 765 (75.0%) |

Both blocked clean days are extreme drift alone (z 9.4 and 8.4), with no rule broken, and they are the same two days
in every fit. No check and no fit stopped with an error. A check took 0.16 seconds on average, and 0.24 with
`unit_signature` on. What the default fit caught, in days of 30:

| Fault | On 10% of rows | On all rows |
|---|---|---|
| A number column emptied; codes outside the reference; rows sent twice; fare and tips swapped; timestamps 5 hours late; the sign of the fare flipped; two payment types swapped; rows of yesterday's batch mixed in | 30 | 30 |
| The end time moved 2 days later | 30 | 30 |
| Tips set to zero, the total kept | 8 | 30 |
| Miles turned into kilometres | 3 | 29 |
| Miles turned into kilometres for the most frequent company only | 1 | 9 |
| The total lowered by the toll | 2 | 4 |

| Fault | Default fit, days caught of 30 |
|---|---|
| Yesterday's batch with its timestamps moved a day later | 30 |
| Only 10% of the rows arrive | 30 |
| 10% of the rows missing | 1 |
| 50% of the rows missing (made twice, each time with other random rows) | 1 and 1 |
| The most frequent company loses half its rows; all its rows | 1; 1 |
| The batch plus the rows of the batch a week before, moved a week later | 2 |

The experimental parts each had a mark fixed beforehand. The cost mark: the part blocks no clean day that the default
fit passes. The gain mark: on its own fault it blocks at least 90% of the faulty batches and at least 10 points more
than the default fit. Two parts had marks of their own. `min_hold`: at least 11 more of the 1,020 faulty batches
blocked. `audit`, where every rule that broke on 2 or more of April's 30 clean days is dropped: in May and June the
blocked clean days fall by at least half (gain), and the table's faults caught fall by no more than 2 points (cost).

| Part | Cost mark | Its own fault: caught with the part / by the default fit | Gain mark |
|---|---|---|---|
| check `presence` | met | the most frequent company gone: 30 of 30 / 1 of 30 | met |
| check `row_count` | met | half, a tenth, or a second week's rows on top: 68 of 90 / 33 of 90 | not met |
| check `unit_signature` | met | one company's miles turned into kilometres: 9 of 30 / 9 of 30 | not met |
| rule kind `non_negative` | met | a flipped sign: 60 of 60 / 60 of 60 | not shown: the default fit already caught it |
| rule kind `not_after_day` | met | (no rule learned: "date = batch day" already held) | not testable here |
| rule kind `product` | met | (no product in this data) | no target here |
| option `min_hold=0.8` | met | all 1,020: 693 / 693 | not met: one more rule, no batch changed between pass and block |
| command `audit` | met | May and June, before and after: clean days blocked 0 of 61 and 0 of 61; the table's faults 371 of 480 and 371 of 480 (no rule broke on 2 or more days, so none was dropped) | not shown: there was no blocked clean day to remove |

Found after the test, by reading the recorded verdicts, what each fit had learned, and counts of the data:

- One of the two blocked clean days, 14 April, was also a day with faults. The default fit blocked 33 of its 34 faulty
  batches, 9 of them for the clean day's own reason and nothing else. Every "1" of the default fit above (rows
  missing, the company's rows, one company's miles on 10% of rows) is that day: on the 29 days whose clean batch
  passes, the default fit caught none of those. Without that day it caught 534 of 696 of the table's faults (76.7%)
  and 660 of 986 of all (66.9%).
- The second week on top was caught by the default fit on 2 and 5 April only. There the added rows came from history,
  and `resend_hash` knew them.
- `row_count` caught the batch with a tenth of its rows and the batch with a second week on top on 30 of 30 days each
  (the default fit: 30 and 2). Half a day's rows, made twice, it caught on 9 and on 8 of 30 days only, 14 April among
  them, and it gave a note on most of the other days. The 8 count in its 68 of 90; the 9, against the default
  fit's 1, are the whole step from 558 to 566 in the table. The test months had about 28% more rows a day than
  history, so half of a spring day's rows was close to the count of a winter day. On 43 of the 91 clean days it gave
  a note for more rows than any past batch of that weekday.
- `unit_signature` did not watch the miles column. As whole columns it watched tips, tolls, extras and the four
  coordinates; inside groups the same, and the trip's seconds in 3 groups. It saw nothing; it did not look and miss.
  Why it left the miles out was not looked into.
- Lowering the total by the toll changes few rows: the toll is zero on about 99 trips in 100 in every past batch.
- With `min_hold=0.8` the one added rule added itself to the alarm of 120 batches that were blocked anyway.
- `presence` missed the company that lost half its rows (1 of 30), as on the earlier data. It gave notes on 73 of the
  91 clean days.
- The default fit gave at least one note on 72 of the 91 clean days: on 65 of them a company name that history did
  not have, and on 34 more rows than any past batch.

This is one data set. `presence` meeting its mark here and the others not is a result for these trips, not a law.

> This site provides applications using data that has been modified for use from its original source,
> www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the
> content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this
> site is subject to change at any time. It is understood that the data provided at this site is being used at one’s
> own risk.

How to read this honestly:

- The drift monitor is a re-implementation in the style of Deequ's anomaly checks, not Deequ itself.
- batchgate was built and improved on these three datasets. Version 0.1 was tested on the grid data before that data
  had been looked at (3.3% / 87.8%); versions 0.2 and 0.3 fix and add things after seeing all three, so their numbers
  here are not a clean test. Expect less on your data.
- On the taxi data 6 of the 8 false alarms come from the extreme-drift block (a few very large fares on a day), not
  from rules. `--rules-only` avoids them at the cost of some recall.
- `resend_hash` is the one part of 0.3 with a clean test. The test was fixed in writing first, then run once on a
  fourth dataset that had not been looked at (Iowa liquor sales 2024, one batch per sale date): the re-sent day was
  blocked on 26 of 26 days, against 1 of 26 for 0.2, with the same false alarms (4 of 79 clean days).
- `completeness_all` was changed after that test (it now watches completeness only), and it gains on one dataset of
  four. Its numbers are not a clean test.
- On the data they were built on, with no added false alarm, `presence` took "the most frequent group is missing"
  from under 10% of days to 100% (taxi, airline) and to 73% (Iowa), and `unit_signature` took a miles-to-kilometres
  change on every taxi row from 13% to 100%. A group that loses half its rows is still missed. On the one data set not
  seen before, `presence` did the same (3% to 100%) and `unit_signature` did nothing, because it did not watch the
  column.
- The default fit caught 77.5% of the table's faults on the data not seen before, against 83.3%, 89.9% and 95.8% on
  the three data sets it was built on.

**Where it is weak.** Faults that keep every rule true are left to the drift log: a unit change on a column with no
rule, a group that loses part of its rows, a number column emptied on a small share of rows when it already had gaps.
Rows that are simply missing are seen by the drift log only when the batch is small against all of history, so a Monday
with a Sunday's rows passes; `row_count` (experimental) looks at the count by weekday. Data whose rules are only nearly
true gives fewer rules (the grid's generation-by-fuel sum holds on 82% of rows) unless `--min-hold` (experimental)
lowers the limit. On the one data set not seen before, only `presence` met its gain mark. Rules learned in winter can
break in summer (all grid false alarms are of this kind): learn from history that covers the seasons you will check, and drop
rules that turn out to be seasonal (`batchgate audit` finds them on later batches). Order rules between unrelated
columns (`delay <= distance`) are harmless noise; `--skip order` removes them.

In a batch with more rows than usual, the drift log sees new values only when the count of different values grew
faster than the rows did: 30% more rows hide up to 30% more different values (0.5.0 blocked such a batch, and blocked
clean growth as well). A `domain` or `reference` rule on the column still catches values it has not seen.

## Reporting a problem

batchgate runs on your machine and sends nothing anywhere, so a problem reaches us only if you report it. Please
open an issue at https://github.com/mkirshad/batchgate/issues and include the output of:

```bash
batchgate info rules.json     # versions, and counts from the rules file: no column names, no values
```

`batchgate info` shows no column name and no value. The rules file itself does hold real values (allowed codes,
key-to-value pairs, column names): share it only where your data may go.

On the command line a blocked batch exits with 1. Anything that stops the check from running (a file not found, a
wrong option, an unexpected error) exits with 2 and says why, so a pipeline can tell the two apart.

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

batchgate combines known ideas; it does not claim a new method. That includes the checks added in 0.3.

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
- `presence`: Bylois, Neven, Vansummeren. *Stable Conditional Metrics for Data Ingestion Validation.* ADBIS 2023
  (metrics per value of a column, compared with their own history); the `dimension_anomalies` test of the
  [Elementary](https://docs.elementary-data.com/data-tests/anomaly-detection-tests/dimension-anomalies) dbt package.
- `unit_signature`: unit inconsistencies as a class of fault are described in Khaki, *Progressive Cleaning and Mining
  of Uncertain Smart Water Meter Data*, 2020 ([arXiv 2002.02552](https://arxiv.org/abs/2002.02552)).

## About

batchgate is written and maintained by Muhammad Kashif Irshad at [IrshadOS](https://IrshadOS.com/), which builds data
pipelines, AI integrations and SaaS. Project page with examples and results:
https://IrshadOS.com/open-source/batchgate/

## License

MIT
