# What was measured

Every number batchgate has, the bad ones too. Each section says which version was measured and whether the data had
been seen before.

In short:

- **One test on data not seen before** (City of Chicago taxi trips, planned in writing, run once, measured on 0.7.0):
  the default fit blocked 2 of 91 clean days, caught 558 of 720 of the usual twelve faults (77.5%) and 693 of 1,020
  of all faulty batches (67.9%). With `presence` added it caught 722 of 1,020 (70.8%): the most frequent company
  gone was caught on 30 of 30 days, against 1 of 30 without it. `row_count` caught 68 of 90 of its own faults and
  missed its mark.
- **0.8.0 switches `presence` on by default**: the floor, one of its two lines, with a rule for small batches. On
  those same Chicago batches the 0.8.0 default gives the pass or block that 0.7.0 gave with `presence` added, on each
  of the 1,111 batches.
- **On the three data sets it was built on**, so not a clean test: 83.3%, 89.9% and 95.8% of the twelve faults, with
  8, 0 and 4 of 91 clean days blocked (0.6.0).
- That is one data set not seen before, and four seen. Expect less on your data.

## 0.8.0: `presence` by default

Up to 0.7.0 `presence` was experimental and had two lines:

- **the floor**: a value that had 20 rows or more on most past days is gone, or has under a third of its smallest
  past share of rows (`store=117 keeps at least 1.10% of rows (today 0.00%)`);
- **the count of absent values**: of the values that were in every past batch, more are absent today than history
  ever showed (`always-present values absent: 1 of 49 (store=100)`).

0.8.0 switches the floor on by default, under the name `presence`. The count of absent values stays experimental
under a name of its own, `absent_values`. Why, and what it costs:

**Made-up data, where the count of absent values blocked clean batches.** 30 histories of 30 batches each, and 100
clean batches per history, measured on 0.7.0 with `presence` added:

| Made-up data | Clean batches blocked with both lines | Without `presence` |
|---|---|---|
| Sales lines with a whole-number quantity that is read as a code | 36 of 3,000; the worst history 7 of 100 | 0 |
| Invoices, 400 rows a day over 40 stores | 3 of 3,000 | 0 |
| Invoices, 250 rows a day over 40 stores | 26 of 3,000; the worst history 10 of 100 | 1 |

Every one of these blocks came from the count of absent values. A value with about six rows a day is in every one
of 30 past batches by luck, and then misses a day by luck; when history never showed a value absent, one absent
value is already over the limit. The floor alone blocked 0 of 1,200 clean batches of the sales data.

**Made-up data, where the floor blocked clean batches too: a batch far smaller than the past ones.** This was found
while 0.8.0 was built. In a batch of 300 rows a store that is usually 1.7% of the rows is due 5, and has none by
chance. Where the past batches all have one size the drift log blocks so small a batch anyway. Where they differ in
size it does not, and the floor alone then blocked clean batches. So in 0.8.0 a value blocks only in a batch where
it is due 20 rows at its usual share; under that the fall is a note (`too few rows today to block`). Invoices over
60 stores, 200 clean batches at each of 16 sizes from 100 to 2,000 rows, counting the batches that `presence` alone
blocked:

| Past batches | Without that rule | With it |
|---|---|---|
| 1,400 to 2,600 rows a day | 534 of 3,200: none from 1,100 rows up, 156 of 200 at 300 rows | 0 of 3,200 |
| 2,400 rows on weekdays, 1,300 at weekends | 276 of 3,200 | 0 of 3,200 |
| 2,000 rows every day | 0 of 3,200 | 0 of 3,200 |

With the rule, a store gone from a batch of the usual size was still blocked each time: 38 of 38, 13 of 13 and 59 of
59 stores. The 20 rows were chosen on this made-up data: 15 still blocked 4 of 3,200 clean batches, and 30 began to
miss a store that was gone (35 of 38). On twelve more made-up histories (30 to 400 stores, even and skewed, three
patterns of batch size, batches from 5% to 100% of the usual size) the default blocked 0 of 9,600 clean batches by
`presence` alone, and every value it held still blocked when it was gone from a batch of the usual size.

**The Chicago data** (not seen before 0.7.0 was tested; it has been looked at since, so this is not a second clean
test). Run again on the code of 0.8.0, on pandas 3.0.5:

- With `--skip presence`, all 1,111 verdicts are the ones the 0.7.0 default gave: the same pass or block, reasons,
  breaks and drift score. 2 of 91 clean days blocked, 693 of 1,020 faulty batches caught.
- With the 0.8.0 default, each of the 1,111 batches has the pass or block that 0.7.0 gave with `presence` added: 2
  of 91 clean days blocked, 722 of 1,020 faulty batches caught (70.8%). The floors learned are the same.
- The count of absent values, which the default leaves out, spoke on 62 of the 1,020 faulty batches in 0.7.0. Each
  of them was blocked by something else as well.
- The rule for small batches spoke on 23 faulty batches, all of one fault ("only 10% of the rows arrive"): 41 breaks
  of the floor became notes there. Each of those batches was blocked by something else. It spoke on no clean day.
- With `presence` on, a clean day carries at least one note on 82 of 91 days, against 72 without it. `presence`
  itself gave a note ("a value a little under its smallest past share") on 73 of the 91 clean days. Notes never
  block.

**The four data sets it was built on**, so not a clean test. History is January to March 2024; checked are every
clean day of April to June 2024, the data set's own faults on every third day at 10% and at 100% of rows, and the
most frequent group losing all, or half, of its rows. Each cell: without `presence` / the 0.8.0 default / the
default plus `absent_values`.

| Data | Clean days blocked | Faulty batches caught | The most frequent group gone | It loses half its rows |
|---|---|---|---|---|
| NYC yellow taxi | 8 / 8 / 8 of 91 | 604 / 632 / 632 of 780 | 2 / 30 / 30 of 30 days | 2 / 2 / 2 of 30 |
| US airline on-time | 0 / 0 / 0 of 91 | 648 / 677 / 677 of 780 | 1 / 30 / 30 of 30 | 0 / 0 / 0 of 30 |
| US EIA-930 power grid | 4 / 4 / 4 of 91 | 750 / 750 / 750 of 780 | 30 / 30 / 30 of 30 | 30 / 30 / 30 of 30 |
| Iowa liquor sales | 4 / 4 / 4 of 79 | 422 / 439 / 444 of 572 | 1 / 18 / 19 of 26 | 1 / 1 / 3 of 26 |

- `presence` blocked no clean day more on any of them.
- With `--skip presence`, every verdict on all four is the one the 0.7.0 default gave: pass or block, the reasons,
  each break and the drift score (3,264 batches). On the taxi, airline and power grid data the 0.8.0 default gives the pass or block that 0.7.0 gave with
  `presence` added, on every batch.
- On the Iowa data the 0.8.0 default caught five faulty batches fewer than 0.7.0 did with `presence` added. In all
  five the count of absent values had spoken, which the default leaves out. In two of them ("rows missing", half the
  rows) a floor would have blocked as well, and the rule for small batches made it a note: the value was due under
  20 rows that day.
- The same rule spoke on two clean Iowa days, small ones that the drift log blocks: 0.7.0 with `presence` had
  counted 88 and 91 "rules clearly broken" there, and 177 of those were floors of values that were due under 20
  rows. They are notes now.
- On the power grid data the drift log already caught the group that was gone.
- A group that loses half its rows is still missed, except where the drift log sees it.

What the default does not catch: a value with few rows a day that sends nothing (a small store). It is under the 20
rows the floor asks for. `--add absent_values` catches it, with the weakness shown above.

## One test on data not seen before (0.7.0)

Nearly every other number on this page comes from data the library was built or tuned on. For 0.7.0 the plan was
written down before any row of a fifth data set was read: the faults, the pass marks, and the rule that the run
happens once on the frozen code and every number is printed, good or bad. The data: City of Chicago, "Taxi Trips
(2024-)" from the Chicago Data Portal, 3,163,930 trips, one batch per start day. History is January to March 2024
(91 batches, about 15,300 rows a day), the test is every day of April to June 2024 (91 clean batches, about 19,500
rows a day). On 30 test days the twelve faults of the table further down were injected at both strengths (720 bad
batches), and ten more faulty batches a day, most of them aimed at the experimental parts (1,020 in all).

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
`presence` in this section is the one of 0.7.0, with both of its lines; the gain it shows here came from the floor
alone (see the section on 0.8.0 above).

> This site provides applications using data that has been modified for use from its original source,
> www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the
> content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this
> site is subject to change at any time. It is understood that the data provided at this site is being used at one’s
> own risk.

## The data it was built on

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

**0.6.0** was run on the same batches, on the Iowa data (see "How to read this honestly"), and on batches with half
or nine tenths of their rows missing: 3,264 batches, none of them a clean test. A new 0.6.0 fit gives the verdict
0.5.0 gave on 3,253 of them. The same clean batches are blocked (8, 0 and 4 of 91; Iowa 4 of 79). Eleven faulty
batches are no longer blocked: ten with a drift z between 6 and 8, just under the limit, and one whose slight rule
breaks no longer meet unusual drift (z 4.1 before, 2.6 now). On the table's faults 0.6.0 catches 83.3% (taxi), 89.9%
(airline) and 95.8% (grid). That is the price of two changes to the drift log (see "When to fit again" in the
README): a count of different values is judged per usual row when a batch has more rows than usual, and with a
spread of at least 1%. What they buy shows on made-up data only: with 1.5% more rows a week, 0.5.0 blocked every
clean batch from week 9, and 0.6.0 blocked none in 77 weeks.

The small notes of 0.6.0 came on 5 of 91 clean days (grid), 20 of 91 (taxi), 75 of 91 (airline) and 73 of 79 (Iowa).
On the last two it is mostly one rule a day, of the kind "each key has one value": true of all history when it was
learned, and a little broken by later data. `batchgate audit` names such a rule and `batchgate drop` removes it.

## The experimental rule kinds on the data it was built on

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
- On data not seen before (the Chicago taxi trips above) no product was learned and 9 never-negative
  rules were. They blocked no clean day more, and the flipped sign was already blocked on 60 of 60 batches without them.

## How to read this honestly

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

## Where it is weak

Faults that keep every rule true are left to the drift log: a unit change on a column with no rule, a group that
loses part of its rows, a number column emptied on a small share of rows when it already had gaps. Rows that are
simply missing are seen by the drift log only when the batch is small against all of history, so a Monday with a
Sunday's rows passes; `row_count` (experimental) looks at the count by weekday. Data whose rules are only nearly
true gives fewer rules (the grid's generation-by-fuel sum holds on 82% of rows) unless `--min-hold` (experimental)
lowers the limit. On the one data set not seen before, only `presence` met its gain mark, and it holds only values
with 20 rows or more on most days: a small store that sends nothing passes. Rules learned in winter
can break in summer (all grid false alarms are of this kind): learn from history that covers the seasons you will
check, and drop rules that turn out to be seasonal (`batchgate audit` finds them on later batches). Order rules
between unrelated columns (`delay <= distance`) are harmless noise; `--skip order` removes them.

In a batch with more rows than usual, the drift log sees new values only when the count of different values grew
faster than the rows did: 30% more rows hide up to 30% more different values (0.5.0 blocked such a batch, and blocked
clean growth as well). A `domain` or `reference` rule on the column still catches values it has not seen.
