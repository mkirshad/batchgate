"""Make one week of nightly invoice files for the demo, some of them faulty.

    python make_demo_data.py          (first: 30 days of history and the table of stores)
    python make_week.py [folder]      (default folder: demo)

Writes demo/week/2024-03-31.csv to demo/week/2024-04-06.csv. The files are the same every time.
The faults are made up for the demo; each is a mistake that happens in real pipelines:

    2024-03-31  clean
    2024-04-01  the tax of one invoice in ten is 0 while the total still includes it
    2024-04-02  clean
    2024-04-03  the file of 2024-04-02 delivered again
    2024-04-04  one invoice in twenty comes from a store that is not in the table of stores
    2024-04-05  every amount in cents instead of dollars
    2024-04-06  store 117 sent nothing: its rows are missing
"""
import sys
from pathlib import Path

import pandas as pd

from make_demo_data import invoices

DAYS = pd.date_range("2024-03-31", periods=7)
AMOUNTS = ("net", "tax", "shipping", "total")


def week():
    clean = {d.strftime("%Y-%m-%d"): invoices(d, 400, 31 + i) for i, d in enumerate(DAYS)}
    out = dict(clean)

    tax = clean["2024-04-01"].copy()
    tax.loc[tax.index % 10 == 0, "tax"] = 0.0
    out["2024-04-01"] = tax

    out["2024-04-03"] = clean["2024-04-02"].copy()

    store = clean["2024-04-04"].copy()
    store.loc[store.index % 20 == 0, "store"] = 999
    out["2024-04-04"] = store

    cents = clean["2024-04-05"].copy()
    for column in AMOUNTS:
        cents[column] = (cents[column] * 100).round(2)
    out["2024-04-05"] = cents

    last = clean["2024-04-06"]
    out["2024-04-06"] = last[last["store"] != 117].reset_index(drop=True)
    return out


def main(folder="demo"):
    out = Path(folder) / "week"
    out.mkdir(parents=True, exist_ok=True)
    for day, frame in week().items():
        frame.to_csv(out / (day + ".csv"), index=False, lineterminator="\n", float_format="%.2f")
    print("wrote 7 nightly files to %s" % out)


if __name__ == "__main__":
    main(*sys.argv[1:2])
