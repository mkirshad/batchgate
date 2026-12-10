"""Make a small demo: 30 days of invoices as history, a good batch, a bad one, and a table of stores.

    python make_demo_data.py [folder]        (default folder: demo)

The files are the same, byte for byte, every time. In the bad batch the tax of one invoice in ten is set to 0
while the total still includes it, so `total = net + tax + shipping` breaks.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

STORES = list(range(100, 140))
REGIONS = {0: "North", 1: "South", 2: "East", 3: "West"}


def invoices(day, n, seed):
    rng = np.random.default_rng(seed)
    net = rng.gamma(2.0, 30.0, n).round(2)
    exempt = (rng.random(n) < 0.1).astype(int)
    tax = np.where(exempt == 1, 0.0, (net * 0.17).round(2))
    shipping = rng.choice([0.0, 3.5, 7.0], n)
    store = rng.choice(STORES, n)
    seconds = np.sort(rng.integers(8 * 3600, 22 * 3600, n))
    return pd.DataFrame({
        "invoice_time": (pd.Timestamp(day) + pd.to_timedelta(seconds, unit="s")).strftime("%Y-%m-%d %H:%M:%S"),
        "invoice_id": seed * 10000 + np.arange(n),
        "store": store,
        "region": [REGIONS[s % 4] for s in store],
        "channel": rng.choice(["web", "shop", "phone"], n, p=[0.5, 0.35, 0.15]),
        "exempt": exempt,
        "net": net, "tax": tax, "shipping": shipping,
        "total": (net + tax + shipping).round(2),
    })


def main(folder="demo"):
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    days = pd.date_range("2024-03-01", periods=30)
    history = pd.concat([invoices(d, 400, i + 1) for i, d in enumerate(days)], ignore_index=True)
    good = invoices("2024-03-31", 400, 31)
    bad = good.copy()
    bad.loc[bad.index % 10 == 0, "tax"] = 0.0
    csv = dict(index=False, lineterminator="\n", float_format="%.2f")
    history.to_csv(out / "history.csv", **csv)
    good.to_csv(out / "good.csv", **csv)
    bad.to_csv(out / "bad.csv", **csv)
    pd.DataFrame({"store_id": STORES}).to_csv(out / "stores.csv", **csv)
    print("wrote history.csv (30 days), good.csv, bad.csv and stores.csv to %s" % out)


if __name__ == "__main__":
    main(*sys.argv[1:2])
