import numpy as np
import pandas as pd
import pytest

from batchgate import Gate
from batchgate.cli import main

STORES = list(range(100, 160))
REFS = {"stores": set(STORES)}
DAY = "2024-02-10"


def batch(day=DAY, n=2000, seed=0, scale=1.0):
    """Synthetic invoices: total = net + tax + shipping; tax = 0 for exempt customers; store ids from a table;
    each store belongs to one region; order ids are unique."""
    rng = np.random.default_rng(seed)
    net = (rng.gamma(2.0, 40.0, n) * scale).round(2)
    exempt = rng.random(n) < 0.1
    tax = np.where(exempt, 0.0, (net * 0.17).round(2))
    ship = rng.choice([0.0, 4.99, 9.99], n)
    store = rng.choice(STORES, n)
    return pd.DataFrame({
        "invoice_time": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
        "order_id": np.arange(n) + seed * 100000, "store": store,
        "region": pd.Series(store % 4).map({0: "N", 1: "S", 2: "E", 3: "W"}).to_numpy(),
        "channel": rng.choice(["web", "shop", "phone"], n), "exempt": exempt.astype(int),
        "net": net, "tax": tax, "shipping": ship, "total": (net + tax + ship).round(2)})


def history(**kw):
    return [(d, batch(d, seed=i, **kw)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]


@pytest.fixture(scope="module")
def gate():
    return Gate.fit(history(), refs=REFS)


def check(gate, df, day=DAY, refs=REFS):
    return gate.check(df, pd.Timestamp(day), refs)


def broken(v):
    return " | ".join(b.rule for b in v.breaks)


def test_learns_the_rules(gate):
    text = "\n".join(gate.describe())
    for want in ["total = net + tax + shipping", "store in stores", "tax = 0 when exempt = 1",
                 "channel in its 3 known values", "order_id has no repeated values", "no fully duplicated rows",
                 "each store has one region", "date(invoice_time) = batch day"]:
        assert want in text, want


def test_clean_batches_pass(gate):
    for i in range(20):
        v = check(gate, batch(seed=100 + i))
        assert not v.block, str(v)


FAULTS = {
    "part of total dropped": lambda d, r: d.assign(tax=d.tax.where(~r, 0.0)),
    "code outside reference": lambda d, r: d.assign(store=d.store.where(~r, 999)),
    "sign flipped": lambda d, r: d.assign(net=d.net.where(~r, -d.net)),
    "date shifted": lambda d, r: d.assign(invoice_time=d.invoice_time.where(~r, d.invoice_time + pd.Timedelta(days=1))),
    "flag flipped": lambda d, r: d.assign(exempt=d.exempt.where(~r, 1 - d.exempt)),
    "unknown text value": lambda d, r: d.assign(channel=d.channel.where(~r, "??")),
    "lookup broken": lambda d, r: d.assign(region=d.region.where(~r, "N")),
    "rows duplicated": lambda d, r: pd.concat([d, d[r]], ignore_index=True),
    "values emptied": lambda d, r: d.assign(net=d.net.where(~r, np.nan)),
}


@pytest.mark.parametrize("fault", list(FAULTS))
def test_faults_on_10_percent_of_rows_are_blocked(gate, fault):
    d = batch(seed=200)
    rows = pd.Series(np.random.default_rng(1).random(len(d)) < 0.1)
    v = check(gate, FAULTS[fault](d, rows))
    assert v.block and v.breaks, str(v)


def test_lost_column_blocks(gate):
    assert check(gate, batch(seed=300).drop(columns=["tax"])).block


def test_empty_batch_blocks(gate):
    assert check(gate, batch(seed=301).iloc[:0]).block


def test_csv_style_text_columns_are_read_as_their_history_types(gate):
    d = batch(seed=302)
    d["invoice_time"] = d["invoice_time"].astype(str)
    d["net"] = d["net"].map(repr)
    d["store"] = d["store"].astype(str)
    v = check(gate, d)
    assert not v.block, str(v)


def test_column_that_no_longer_holds_numbers_blocks(gate):
    d = batch(seed=303)
    d["net"] = d["net"].astype(object)
    d.loc[:300, "net"] = "n/a"
    v = check(gate, d)
    assert v.block and "net holds numbers" in broken(v)


def test_reference_keys_given_as_text_still_match(gate):
    assert not check(gate, batch(seed=304), refs={"stores": {str(s) for s in STORES}}).block
    d = batch(seed=304)
    d.loc[:300, "store"] = 999
    assert check(gate, d, refs={"stores": {str(s) for s in STORES}}).block


def test_large_amounts_keep_the_sum_rule():
    g = Gate.fit(history(scale=20000.0), refs=REFS)
    assert any("total = net + tax + shipping" in r for r in g.describe())
    d = batch(seed=305, scale=20000.0)
    assert not check(g, d).block
    d.loc[:300, "shipping"] += 1.0
    assert "total = net + tax + shipping" in broken(check(g, d))


def test_whole_number_amounts_can_be_declared_numeric():
    def ints(d):
        d = d.copy()
        for c in ["net", "tax", "shipping"]:
            d[c] = (d[c] * 100).round().astype("int64")
        d["total"] = d["net"] + d["tax"] + d["shipping"]
        return d
    h = [(day, ints(df)) for day, df in history()]
    cols = {c: "numeric" for c in ["net", "tax", "shipping", "total"]}
    assert not any("total =" in r for r in Gate.fit(h, refs=REFS).describe())
    assert any("total = net + tax + shipping" in r for r in Gate.fit(h, refs=REFS, kinds=cols).describe())


def test_skip_and_drop(gate):
    g = Gate.fit(history(), refs=REFS, skip=["order", "not_null"])
    text = "\n".join(g.describe())
    assert "<=" not in text and "never empty" not in text
    n = len(g.rules)
    gone = g.drop(1)
    assert len(g.rules) == n - 1 and "total =" in gone[0]
    with pytest.raises(ValueError):
        Gate.fit(history(), skip=["nonsense"])


def test_rules_only_never_blocks_on_drift_alone(gate, tmp_path):
    few = batch(seed=307).iloc[:60]                    # 97% of the rows missing: drift only, no rule broken
    assert check(gate, few).block
    p = tmp_path / "rules.json"
    gate.save(p)
    g = Gate.load(p)
    g.drift_block = None
    v = check(g, few)
    assert not v.block and v.drift_z > 8
    g.save(p)
    assert Gate.load(p).drift_block is None


def test_history_without_days(gate):
    g = Gate.fit([df for _, df in history()], refs=REFS)
    assert not any("batch day" in r for r in g.describe())
    assert not g.check(batch(seed=306), refs=REFS).block


def test_save_and_load_give_the_same_verdicts(gate, tmp_path):
    p = tmp_path / "rules.json"
    gate.save(p)
    g2 = Gate.load(p)
    assert g2.describe() == gate.describe()
    rows = pd.Series(np.random.default_rng(2).random(2000) < 0.1)
    for name, f in FAULTS.items():
        d = f(batch(seed=400), rows)
        assert broken(check(g2, d)) == broken(check(gate, d)), name
    assert not check(g2, batch(seed=401)).block


def test_needs_reference_tables(gate):
    with pytest.raises(ValueError):
        gate.check(batch(), pd.Timestamp(DAY))


def test_cli(tmp_path, capsys):
    hist = pd.concat([batch(d, n=500, seed=i) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))])
    hist.to_csv(tmp_path / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(tmp_path / "stores.csv", index=False)
    ref = "stores=%s:id" % (tmp_path / "stores.csv")
    rules = str(tmp_path / "r.json")
    assert main(["fit", str(tmp_path / "hist.csv"), "--split-by", "invoice_time", "-o", rules, "--ref", ref]) == 0
    good = batch("2024-02-01", n=500, seed=99)
    good.to_csv(tmp_path / "good.csv", index=False)
    bad = good.copy()
    bad.loc[:100, "tax"] = 0.0
    bad.to_csv(tmp_path / "bad.csv", index=False)
    late = good.copy()
    late.loc[:100, "invoice_time"] += pd.Timedelta(days=2)
    late.to_csv(tmp_path / "late.csv", index=False)
    args = ["-r", rules, "--ref", ref, "--day", "2024-02-01"]
    assert main(["check", str(tmp_path / "good.csv")] + args) == 0
    assert main(["check", str(tmp_path / "bad.csv")] + args) == 1
    assert main(["check", str(tmp_path / "late.csv")] + args) == 1
    capsys.readouterr()
    assert main(["show", rules]) == 0
    shown = capsys.readouterr().out
    assert "  1  total = net + tax + shipping" in shown
    assert main(["drop", rules, "1"]) == 0
    assert "total =" not in "\n".join(Gate.load(rules).describe())


def test_cli_info_shows_versions_and_counts_but_no_names_or_values(gate, tmp_path, capsys):
    import batchgate
    assert main(["info"]) == 0
    out = capsys.readouterr().out
    assert "batchgate %s" % batchgate.__version__ in out and "pandas %s" % pd.__version__ in out
    rules = str(tmp_path / "r.json")
    gate.save(rules)
    assert main(["info", rules]) == 0
    out = capsys.readouterr().out
    assert "%d rules" % len(gate.rules) in out and "checks stored: completeness_all, presence, resend_hash" in out
    import re
    for name in batch(DAY).columns:                       # a column name as a whole word must not appear
        assert not re.search(r"(?<![A-Za-z_])%s(?![A-Za-z_])" % re.escape(name), out), name


def test_cli_exits_with_2_when_it_cannot_do_its_work(gate, tmp_path, capsys, monkeypatch):
    rules = str(tmp_path / "r.json")
    gate.save(rules)
    good = tmp_path / "good.csv"
    batch("2024-02-01", n=300, seed=99).to_csv(good, index=False)
    assert main(["check", str(tmp_path / "missing.csv"), "-r", rules]) == 2            # no such file
    assert main(["fit", str(good), "-o", str(tmp_path / "x.json")]) == 2              # too few past batches
    assert main(["fit", str(good), "--split-by", "no_such_column", "-o", str(tmp_path / "x.json")]) == 2
    assert main(["drop", rules, "999"]) == 2                                          # no such rule
    err = capsys.readouterr().err
    assert "need at least 5 past batches" in err and "no rule number 999" in err and "may be a bug" not in err

    def broken(*a, **k):
        raise RuntimeError("something nobody planned for")
    monkeypatch.setattr(Gate, "check", broken)
    assert main(["check", str(good), "-r", rules, "--ref", "stores=%s:id" % _stores(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "something nobody planned for" in err and "github.com/mkirshad/batchgate/issues" in err and "batchgate info" in err


def _stores(tmp_path):
    pd.DataFrame({"id": STORES}).to_csv(tmp_path / "stores.csv", index=False)
    return tmp_path / "stores.csv"


def test_drop_refuses_a_number_that_is_not_a_rule(gate):
    import copy
    g = copy.deepcopy(gate)
    for n in (0, len(g.rules) + 1):
        with pytest.raises(ValueError):
            g.drop(n)
    assert len(g.rules) == len(gate.rules)
