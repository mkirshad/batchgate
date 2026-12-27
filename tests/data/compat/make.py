"""Wrote the files in this folder. The tests only read them; they never run this script.

    python tests/data/compat/make.py VERSION [cases]

Run it with the code of one released version first on the path (for example a `git archive` of its tag): it fits
that version on a history made here, saves the rules file as that version wrote it, checks each case with it and
saves the verdicts that version gave. `cases` writes cases.csv, the batches every version is asked about (once).

A later version must load each rules file and give the same verdict on each case: the same pass or block, the same
reasons, the same clear and slight breaks, the same drift. It may add notes.
"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
STORES = list(range(100, 130))
REFS = {"stores": set(STORES)}
DAY = "2024-01-20"
EXPERIMENTAL = ["presence", "unit_signature", "product", "non_negative"]
ADDED = {"0.5.0": EXPERIMENTAL, "0.6.0": EXPERIMENTAL + ["row_count", "not_after_day"],      # what "-add" switches on
         "0.7.0": EXPERIMENTAL + ["row_count", "not_after_day"]}
PRESENCE = ("0.7.0",)        # these also get "-presence": presence alone added, which the default of 0.8.0 equals


def lines(day, seed, n=300):
    """Invoice lines: net = qty x price, total = net + tax + shipping, no tax for an exempt customer, each store in
    one region, line ids never repeat."""
    rng = np.random.default_rng(seed)
    qty = rng.integers(1, 12, n)
    price = rng.gamma(2.0, 12.0, n).round(2) + 0.5
    net = (qty * price).round(2)
    exempt = rng.random(n) < 0.1
    tax = np.where(exempt, 0.0, (net * 0.17).round(2))
    ship = rng.choice([0.0, 4.99, 9.99], n)
    store = rng.choice(STORES, n)
    return pd.DataFrame({
        "invoice_time": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
        "line_id": np.arange(n) + seed * 100000, "store": store,
        "region": pd.Series(store % 3).map({0: "N", 1: "S", 2: "E"}).to_numpy(),
        "channel": rng.choice(["web", "shop", "phone"], n, p=[0.5, 0.3, 0.2]), "exempt": exempt.astype(int),
        "qty": qty, "price": price, "net": net, "tax": tax, "shipping": ship,
        "total": (net + tax + ship).round(2)})


def history():
    return [(d, lines(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=14))]


def cases():
    good = lines(DAY, seed=50)
    out = {"good": good}
    d = good.copy()
    d.loc[:89, "tax"] = 0.0
    out["tax_dropped"] = d                                   # a clear break of the sum
    d = good.copy()
    d.loc[7, "total"] += 5.0
    out["one_bad_row"] = d                                   # a slight break
    d = good.copy()
    for c in ("price", "net", "tax", "shipping", "total"):
        d[c] = (d[c] * 100).round(2)
    out["unit"] = d                                          # money in another unit: every sum still holds
    d = good.copy()
    d.loc[:14, "channel"] = "??"
    out["unknown_channel"] = d
    d = good.copy()
    d.loc[d.index[d["channel"] == "phone"][3:], "channel"] = "web"
    out["thin_channel"] = d                                  # one channel nearly gone
    d = good.copy()
    d["invoice_time"] += pd.Timedelta(days=1)
    out["again"] = d                                         # checked on the next day, with `good` as the previous batch
    d = good.copy()
    d.loc[7, "price"] = np.inf
    d.loc[7, "total"] += 5.0
    out["infinite"] = d                                      # a note and a slight break with the same rate, in that order
    return out


def read_cases():
    new = tuple(int(x) for x in pd.__version__.split(".")[:2]) >= (3, 1)          # 3.1 reads digit for digit unasked
    exact = {} if new else {"float_precision": "round_trip"}
    df = pd.read_csv(HERE / "cases.csv", **exact)
    return {k: g.drop(columns="case").reset_index(drop=True) for k, g in df.groupby("case", sort=False)}


def as_dict(v):
    return {"block": bool(v.block), "reasons": [str(r) for r in v.reasons],
            "breaks": [{"rule": str(b.rule), "rate": float(b.rate), "tolerance": float(b.tolerance), "level": str(b.level),
                        "source": str(getattr(b, "source", "rule"))} for b in v.breaks],
            "drift_z": float(v.drift_z), "drift_metric": str(v.drift_metric)}


def main(version, what=""):
    if what == "cases":
        pd.concat([d.assign(case=k) for k, d in cases().items()], ignore_index=True).to_csv(HERE / "cases.csv", index=False)
    import batchgate
    from batchgate import Gate
    assert getattr(batchgate, "__version__", version) == version, batchgate.__version__
    todo = [("", [])] + ([("-add", ADDED[version])] if version in ADDED else [])
    todo += [("-presence", ["presence"])] if version in PRESENCE else []
    for tag, add in todo:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            g = Gate.fit(history(), refs=REFS, add=add) if add else Gate.fit(history(), refs=REFS)
        name = "rules-%s%s.json" % (version, tag)
        g.save(HERE / name)
        g = Gate.load(HERE / name)
        got = {}
        for k, d in read_cases().items():
            day = pd.Timestamp(DAY) + pd.Timedelta(days=1 if k == "again" else 0)
            prev = read_cases()["good"] if k == "again" else None
            got[k] = as_dict(g.check(d, day, REFS, previous=prev))
        good = read_cases()["good"]
        got["lost_column"] = as_dict(g.check(good.drop(columns=["tax"]), pd.Timestamp(DAY), REFS))
        got["no_day"] = as_dict(g.check(good, None, REFS))
        with open(HERE / ("verdicts-%s%s.json" % (version, tag)), "w", encoding="utf-8", newline="\n") as f:
            json.dump(got, f, indent=1)
            f.write("\n")
        print(name, len(g.rules), "rules;", {k: ("BLOCK" if v["block"] else "pass") for k, v in got.items()})


if __name__ == "__main__":
    main(*sys.argv[1:3])
