import numpy as np
import pandas as pd
import pytest

from batchgate import Gate
from batchgate.cli import main

STORES = list(range(100, 160))


def batch(day, n=2000, seed=0):
    """Synthetic invoices: total = net + tax + shipping; tax = 0 for exempt customers; store ids from a table."""
    rng = np.random.default_rng(seed)
    net = rng.gamma(2.0, 40.0, n).round(2)
    exempt = rng.random(n) < 0.1
    tax = np.where(exempt, 0.0, (net * 0.17).round(2))
    ship = rng.choice([0.0, 4.99, 9.99], n)
    return pd.DataFrame({
        "invoice_time": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
        "store": rng.choice(STORES, n), "exempt": exempt.astype(int),
        "net": net, "tax": tax, "shipping": ship, "total": (net + tax + ship).round(2)})


@pytest.fixture(scope="module")
def gate():
    days = pd.date_range("2024-01-01", periods=30)
    return Gate.fit([(d, batch(d, seed=i)) for i, d in enumerate(days)], refs={"stores": set(STORES)})


def check(gate, df, day="2024-02-10"):
    return gate.check(df, pd.Timestamp(day), {"stores": set(STORES)})


def test_learns_the_rules(gate):
    text = "\n".join(gate.describe())
    assert "total = " in text and "net" in text and "tax" in text and "shipping" in text
    assert "store in stores" in text
    assert "tax = 0 when exempt = 1" in text


def test_clean_batch_passes(gate):
    for i in range(5):
        assert not check(gate, batch("2024-02-10", seed=100 + i)).block


@pytest.mark.parametrize("fault", ["drop_part", "bad_code", "sign", "date", "exempt_flip"])
def test_faults_are_blocked_at_10_percent(gate, fault):
    d = batch("2024-02-10", seed=200)
    rows = np.random.default_rng(1).random(len(d)) < 0.1
    if fault == "drop_part":
        d.loc[rows, "shipping"] = 0.0
        d.loc[rows & (batch("2024-02-10", seed=200).shipping == 0), "net"] += 1   # make sure the sum breaks
    elif fault == "bad_code":
        d.loc[rows, "store"] = 999
    elif fault == "sign":
        d.loc[rows, "net"] = -d.loc[rows, "net"]
    elif fault == "date":
        d.loc[rows, "invoice_time"] += pd.Timedelta(days=1)
    elif fault == "exempt_flip":
        d.loc[rows, "exempt"] = 1 - d.loc[rows, "exempt"]
    v = check(gate, d)
    assert v.block, str(v)
    assert v.breaks


def test_lost_column_blocks(gate):
    assert check(gate, batch("2024-02-10", seed=300).drop(columns=["tax"])).block


def test_save_and_load_give_the_same_verdicts(gate, tmp_path):
    p = tmp_path / "rules.json"
    gate.save(p)
    g2 = Gate.load(p)
    d = batch("2024-02-10", seed=400)
    d.loc[:50, "store"] = 999
    assert check(g2, d).block == check(gate, d).block == True
    assert not check(g2, batch("2024-02-10", seed=401)).block


def test_needs_reference_tables(gate):
    with pytest.raises(ValueError):
        gate.check(batch("2024-02-10"), pd.Timestamp("2024-02-10"))


def test_cli(tmp_path):
    hist = pd.concat([batch(d, n=500, seed=i) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))])
    hist.to_csv(tmp_path / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(tmp_path / "stores.csv", index=False)
    ref = "stores=%s:id" % (tmp_path / "stores.csv")
    assert main(["fit", str(tmp_path / "hist.csv"), "--split-by", "invoice_time", "-o", str(tmp_path / "r.json"), "--ref", ref]) == 0
    good = batch("2024-02-01", n=500, seed=99)
    good.to_csv(tmp_path / "good.csv", index=False)
    bad = good.copy()
    bad.loc[:100, "tax"] = 0.0
    bad.to_csv(tmp_path / "bad.csv", index=False)
    args = ["-r", str(tmp_path / "r.json"), "--ref", ref]
    assert main(["check", str(tmp_path / "good.csv")] + args) == 0
    assert main(["check", str(tmp_path / "bad.csv")] + args) == 1
