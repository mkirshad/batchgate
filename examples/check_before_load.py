"""Check a batch with the Python API before loading it.

    python make_demo_data.py
    python check_before_load.py

Learns rules from demo/history.csv (one batch per day), checks demo/good.csv and demo/bad.csv, and prints each
verdict. Exits with 0 only when the good batch passed and the bad one was blocked.
"""
import sys

import pandas as pd

from batchgate import Gate

DAY = "2024-03-31"


def load(path):
    return pd.read_csv(path, parse_dates=["invoice_time"])


def main():
    history = load("demo/history.csv")
    batches = [(day, rows.reset_index(drop=True)) for day, rows in history.groupby(history["invoice_time"].dt.normalize())]
    refs = {"stores": set(pd.read_csv("demo/stores.csv")["store_id"])}
    gate = Gate.fit(batches, refs=refs)                  # in a real pipeline: fit once, gate.save("rules.json")

    good = gate.check(load("demo/good.csv"), day=DAY, refs=refs)
    print("good.csv:", good)
    bad = gate.check(load("demo/bad.csv"), day=DAY, refs=refs)
    print("bad.csv:", bad)

    if good.block or not bad.block:                      # in a real pipeline: stop before the load when blocked
        print("not as expected: the good batch should pass and the bad one should be blocked", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
