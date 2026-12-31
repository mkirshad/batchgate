"""0.4.0, the faults found when the whole of 0.3.1 was reviewed: a batch sent again that was missed, a batch day
that carries a time, time zones, Decimal values, inputs that crashed, silent cases, and the command line."""
import datetime
import json
import re
import subprocess
import sys
import warnings
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from batchgate import Gate
from batchgate.cli import main
from test_gate import DAY, REFS, STORES, batch, broken, history

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).resolve().parent / "data"
MONEY = ("net", "tax", "shipping", "total")


def run(args):
    try:
        return main(args)
    except SystemExit as e:
        return e.code


def spoil(df):
    out = df.copy()
    out.loc[:300, "tax"] = 0.0
    return out


def resent(v):
    return [b.rule for b in v.breaks if b.source == "resend_hash"]


def notes(v):
    return [b for b in v.breaks if b.level == "note"]


@pytest.fixture(scope="module")
def gate():
    return Gate.fit(history(), refs=REFS)


@pytest.fixture(scope="module")
def good():
    return batch(DAY, seed=77)


# ---------------------------------------------------------------- a batch sent again, whatever its number types

def test_resend_is_recognised_whether_whole_numbers_come_as_ints_or_floats(gate):
    """One file holding all of history gives a whole-number column as floats as soon as one cell is empty on any
    day; that day's own file gives the same column as ints. The rows are the same rows."""
    hist = history()
    again = hist[7][1].copy()
    again["invoice_time"] += pd.Timedelta(days=40)
    day = hist[7][0] + pd.Timedelta(days=40)
    floats = Gate.fit([(d, df.astype({"store": float, "exempt": float})) for d, df in hist], refs=REFS)
    assert any("past batch 8" in r for r in resent(floats.check(again, day, REFS)))                  # ints today
    as_float = again.astype({"store": float, "order_id": float})
    assert any("past batch 8" in r for r in resent(gate.check(as_float, day, REFS)))                 # floats today
    fresh = batch("2024-03-01", seed=500)
    sent_again = fresh.assign(invoice_time=fresh["invoice_time"] + pd.Timedelta(days=1)).astype({"store": float})
    v = gate.check(sent_again, pd.Timestamp("2024-03-02"), REFS, previous=fresh)
    assert v.block and any("the previous batch" in r for r in resent(v))


def test_resend_keeps_very_large_ids_apart():
    """Ids above 2**53 cannot be told apart as floats. Rows that differ only in such an id are different rows."""
    big = 1_200_000_000_000_000_000

    def ids(start, seed, n=600):
        rng = np.random.default_rng(seed)
        return pd.DataFrame({"id": start + 2 * np.arange(n, dtype="int64"), "kind": rng.choice(["a", "b", "c"], n)})
    g = Gate.fit([ids(big + i * 10**6, i) for i in range(8)])
    assert "resend_hash" in g.added
    previous = ids(big + 50 * 10**6, 50)
    today = ids(big + 50 * 10**6 + 1, 51)                     # every id one more than an id of the previous batch
    v = g.check(today, previous=previous)
    assert not resent(v) and not v.block
    assert resent(g.check(previous.copy(), previous=previous))                    # the same rows are still seen


def test_a_rules_file_written_by_0_3_1_still_sees_a_batch_sent_again():
    g = Gate.load(DATA / "rules-0.3.1.json")
    v = g.check(pd.read_csv(DATA / "batch-sent-again.csv"), pd.Timestamp("2024-02-12"), REFS)
    assert v.block and any("past batch 3" in r for r in resent(v))


def test_cli_sees_an_old_batch_sent_again_when_history_was_one_file(tmp_path, capsys):
    days = pd.date_range("2024-01-01", periods=12)
    frames = [batch(d, n=600, seed=i).assign(units=np.arange(600) % 9 + 1) for i, d in enumerate(days)]
    frames[3]["units"] = frames[3]["units"].astype(float)
    frames[3].loc[:5, "units"] = np.nan                       # one day has a few empty cells in `units`
    pd.concat(frames).to_csv(tmp_path / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(tmp_path / "stores.csv", index=False)
    ref = "stores=%s:id" % (tmp_path / "stores.csv")
    rules = str(tmp_path / "rules.json")
    assert run(["fit", str(tmp_path / "hist.csv"), "--split-by", "invoice_time", "-o", rules, "--ref", ref]) == 0
    again = frames[7].copy()
    again["invoice_time"] += pd.Timedelta(days=40)
    again.to_csv(tmp_path / "again.csv", index=False)
    capsys.readouterr()
    assert run(["check", str(tmp_path / "again.csv"), "-r", rules, "--ref", ref]) == 1
    assert "already seen in past batch 8" in capsys.readouterr().out


# ---------------------------------------------------------------- the batch day, and time zones

@pytest.mark.parametrize("day", [datetime.datetime(2024, 2, 10, 6, 30), pd.Timestamp("2024-02-10 23:59:59"),
                                 pd.Timestamp("2024-02-10 06:00", tz="UTC"), pd.Timestamp("2024-02-10 23:00", tz="US/Eastern"),
                                 datetime.date(2024, 2, 10), "2024-02-10", "2024-02-10T06:00:00",
                                 np.datetime64("2024-02-10T06:00")], ids=str)
def test_the_batch_day_may_carry_a_time_or_a_time_zone(gate, good, day):
    """A scheduler hands over its run time, not a bare date. Only the date, as written, is the batch day."""
    assert not gate.check(good, day, REFS).block
    v = gate.check(batch("2024-02-11", seed=77), day, REFS)
    assert v.block and "date(invoice_time) = batch day" in broken(v)


def test_history_days_may_carry_a_time(gate):
    g = Gate.fit([(d + pd.Timedelta(hours=6), df) for d, df in history()], refs=REFS)
    assert g.describe() == gate.describe()


def test_time_columns_with_a_time_zone_are_learned_like_plain_ones(good):
    plain = [(d, df.assign(paid_time=df["invoice_time"] + pd.Timedelta(hours=2))) for d, df in history()]
    want = Gate.fit(plain, refs=REFS).describe()
    assert any("date(invoice_time) = batch day" in r for r in want) and any("invoice_time <= paid_time" in r for r in want)
    zoned = [(d, df.assign(invoice_time=df["invoice_time"].dt.tz_localize("UTC"),
                           paid_time=df["paid_time"].dt.tz_localize("UTC"))) for d, df in plain]
    mixed = [(d, df.assign(invoice_time=df["invoice_time"].dt.tz_localize("UTC"))) for d, df in plain]
    today = good.assign(paid_time=good["invoice_time"] + pd.Timedelta(hours=2))
    for hist in (zoned, mixed):
        g = Gate.fit(hist, refs=REFS)
        assert g.describe() == want
        assert hist[0][1]["invoice_time"].dt.tz is not None                 # the caller's frames are left as they were
        assert not g.check(today, DAY, REFS).block
        assert not g.check(today.assign(invoice_time=today["invoice_time"].dt.tz_localize("UTC")), DAY, REFS).block
        late = today.assign(paid_time=today["invoice_time"] - pd.Timedelta(hours=1))
        assert "invoice_time <= paid_time" in broken(g.check(late, DAY, REFS))


# ---------------------------------------------------------------- Decimal values, mixed columns, wrong inputs

def as_decimal(df):
    return df.assign(**{c: [Decimal("%.2f" % x) for x in df[c]] for c in MONEY})


def test_decimal_columns_are_read_as_numbers(good):
    """A database hands NUMERIC columns over as decimal.Decimal. They are amounts, not text keys."""
    dec = [(d, as_decimal(df)) for d, df in history()]
    floats = [(d, df.astype({c: float for c in MONEY})) for d, df in dec]
    g = Gate.fit(dec, refs=REFS)
    assert g.describe() == Gate.fit(floats, refs=REFS).describe()
    assert any("total = net + tax + shipping" in r for r in g.describe())
    assert isinstance(dec[0][1]["net"].iloc[0], Decimal)                    # the caller's frames are left as they were
    assert not g.check(as_decimal(good), DAY, REFS).block
    holes = as_decimal(good)
    holes.loc[:3, "shipping"] = None                                        # empty cells inside a Decimal column
    v = g.check(holes, DAY, REFS)
    assert not v.block and "holds numbers" not in broken(v)
    v = g.check(as_decimal(spoil(good)), DAY, REFS)
    assert v.block and "total = net + tax + shipping" in broken(v)


def test_a_column_mixing_numbers_and_text_does_not_stop_fit(good, tmp_path):
    def mix(df):
        return df.assign(code=[7 if i % 3 == 0 else "A" for i in range(len(df))])
    g = Gate.fit([(d, mix(df)) for d, df in history()], refs=REFS)
    assert any("code in its 2 known values" in r for r in g.describe())
    g.save(tmp_path / "mixed.json")
    g = Gate.load(tmp_path / "mixed.json")
    assert not g.check(mix(good), DAY, REFS).block
    v = g.check(mix(good).assign(code="B"), DAY, REFS)
    assert v.block and "code in its 2 known values" in broken(v)


def test_history_in_a_wrong_shape_is_refused_in_plain_words(gate):
    h = history()
    for wrong in (dict(h), pd.concat([df for _, df in h]), [df.to_dict("list") for _, df in h], "history.csv"):
        with pytest.raises(ValueError, match="list of"):
            Gate.fit(wrong, refs=REFS)
    assert Gate.fit([[d, df] for d, df in h], refs=REFS).describe() == gate.describe()      # pairs as lists are fine


def test_past_batches_with_different_columns_are_refused():
    h = [(d, df.drop(columns=["channel"]) if i in (2, 5) else df) for i, (d, df) in enumerate(history())]
    with pytest.raises(ValueError, match="channel"):
        Gate.fit(h, refs=REFS)


def test_column_names_must_be_text_and_must_not_repeat(gate, good):
    def numbered(df):
        out = df.copy()
        out.columns = range(df.shape[1])
        return out
    with pytest.raises(ValueError, match="column names"):
        Gate.fit([(d, numbered(df)) for d, df in history()])
    twice = pd.concat([good, good[["net"]]], axis=1)
    with pytest.raises(ValueError, match="column names"):
        Gate.fit([(d, pd.concat([df, df[["net"]]], axis=1)) for d, df in history()], refs=REFS)
    with pytest.raises(ValueError, match="column names"):
        gate.check(twice, DAY, REFS)


def test_kinds_with_a_wrong_column_or_a_wrong_kind_are_refused():
    with pytest.raises(ValueError, match="no_such_column"):
        Gate.fit(history(), refs=REFS, kinds={"no_such_column": "numeric"})
    with pytest.raises(ValueError, match="nonsense"):
        Gate.fit(history(), refs=REFS, kinds={"net": "nonsense"})


# ---------------------------------------------------------------- how each column was read

def test_the_gate_says_how_each_column_was_read(gate, tmp_path):
    assert gate.kinds == {"invoice_time": "time", "order_id": "other", "store": "code", "region": "code",
                          "channel": "code", "exempt": "code", "net": "numeric", "tax": "numeric",
                          "shipping": "numeric", "total": "numeric"}
    text = "\n".join(gate.describe_columns())
    assert re.search(r"amounts:\s+net, tax, shipping, total\s*$", text, re.M)
    assert re.search(r"codes:\s+store, region, channel, exempt\s*$", text, re.M)
    assert re.search(r"keys:\s+order_id\s*$", text, re.M)
    assert re.search(r"dates:\s+invoice_time\s*$", text, re.M)
    hint = [l for l in text.splitlines() if "kinds=" in l]                  # whole numbers are not read as amounts
    assert len(hint) == 1 and "order_id, store, exempt" in hint[0]

    gate.save(tmp_path / "r.json")
    assert Gate.load(tmp_path / "r.json").kinds == gate.kinds
    d = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    del d["kinds"]                                                          # a file written before 0.4.0
    (tmp_path / "old.json").write_text(json.dumps(d), encoding="utf-8")
    old = Gate.load(tmp_path / "old.json")
    assert old.kinds == {} and old.describe_columns() == []

    declared = Gate.fit(history(), refs=REFS, kinds={"exempt": "numeric"})
    assert declared.kinds["exempt"] == "numeric"
    hint = [l for l in declared.describe_columns() if "kinds=" in l]
    assert "order_id, store" in hint[0] and "exempt" not in hint[0]
    floats_only = Gate.fit([(d, df[["net", "tax", "shipping", "total", "region"]]) for d, df in history()])
    assert not [l for l in floats_only.describe_columns() if "kinds=" in l]                # nothing to hint at


def test_sums_that_differ_by_group_are_learned_for_each_group():
    """Guards what 0.3.1 already does: no test ran the search for sums per group."""
    def two(day, seed):
        df = batch(day, seed=seed)
        rng = np.random.default_rng(seed + 500)
        df["vendor"] = rng.choice([1, 2], len(df))
        df["fee"] = rng.choice([0.0, 2.5], len(df))
        df["total"] = (df["total"] + df["fee"].where(df["vendor"] == 2, 0.0)).round(2)      # only vendor 2 adds the fee
        return df
    g = Gate.fit([(d, two(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS)
    shown = "\n".join(g.describe())
    assert "total = net + tax + shipping when vendor=1" in shown
    assert "total = net + tax + shipping + fee when vendor=2" in shown
    today = two(DAY, 77)
    assert not g.check(today, DAY, REFS).block
    bad = today.copy()
    m = (bad["vendor"] == 2) & (bad["fee"] > 0)
    bad.loc[m, "total"] = (bad.loc[m, "total"] - bad.loc[m, "fee"]).round(2)                # the fee is dropped from the total
    v = g.check(bad, DAY, REFS)
    assert v.block and "when vendor=2" in broken(v) and "when vendor=1" not in broken(v)


# ---------------------------------------------------------------- notes and warnings: said, never blocking

def test_new_columns_and_infinite_values_are_noted_and_never_block(gate, good):
    quiet = [n for n in notes(gate.check(good, DAY, REFS)) if n.source != "presence"]
    assert not quiet                                                        # nothing to say about a clean batch
    v = gate.check(good.assign(new_col="x", other=1.5), DAY, REFS)
    said = [n for n in notes(v) if n.source == "batch"]
    assert not v.block and len(said) == 1 and "new_col" in said[0].rule and "other" in said[0].rule
    assert "new_col" in str(v)

    inf = good.copy()
    inf.loc[:4, "net"] = np.inf
    inf.loc[:4, "total"] = np.inf
    v = gate.check(inf, DAY, REFS)
    said = [n for n in notes(v) if n.source == "batch"]
    assert not v.block and len(said) == 1
    assert "infinite" in said[0].rule and "net" in said[0].rule and "total" in said[0].rule and "tax" not in said[0].rule
    assert said[0].rate == pytest.approx(5 / len(inf))
    assert json.loads(json.dumps(v.to_dict()))["breaks"][-1]["level"] == "note"


def test_an_empty_past_batch_is_left_out_with_a_warning():
    h = history()
    holed = h[:10] + [(h[10][0], h[10][1].iloc[:0])] + h[11:]
    with pytest.warns(UserWarning, match="empty"):
        g = Gate.fit(holed, refs=REFS)
    assert g.to_dict() == Gate.fit(h[:10] + h[11:], refs=REFS).to_dict()    # as if it had not been given
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match="at least 5"):
            Gate.fit(holed[8:13], refs=REFS)                               # five given, four with rows


def test_fit_warns_when_history_is_short():
    h = history()
    with pytest.warns(UserWarning, match="only 6 past batches"):
        Gate.fit(h[:6], refs=REFS)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        Gate.fit(h[:10], refs=REFS)
    assert not [w for w in seen if "past batches" in str(w.message)]


def test_an_empty_batch_has_no_drift_line(gate, good):
    assert str(gate.check(good.iloc[:0], DAY, REFS)) == "BLOCK: the batch is empty"


# ---------------------------------------------------------------- the command line

@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("fixes")
    (d / "past").mkdir()
    days = pd.date_range("2024-01-01", periods=12)
    frames = [batch(day, n=500, seed=i) for i, day in enumerate(days)]
    for day, f in zip(days, frames):
        f.to_csv(d / "past" / ("%s.csv" % day.date()), index=False)
    hist = pd.concat(frames)
    hist.to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    good = batch("2024-02-01", n=500, seed=99)
    bad = good.copy()
    bad.loc[:150, "tax"] = 0.0
    good.to_csv(d / "good.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    assert main(["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "-o", str(d / "rules.json"), "--ref", ref]) == 0
    return {"dir": d, "ref": ref, "rules": str(d / "rules.json"), "hist": hist, "good": good, "bad": bad}


def common(files, *more):
    return ["-r", files["rules"], "--ref", files["ref"], "--day", "2024-02-01"] + list(more)


def test_cli_version_and_python_m(capsys):
    import batchgate
    assert run(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "batchgate %s" % batchgate.__version__
    env = {**__import__("os").environ, "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-m", "batchgate", "--version"], capture_output=True, text=True, env=env)
    assert done.returncode == 0 and done.stdout.strip() == "batchgate %s" % batchgate.__version__


def test_cli_fit_expands_a_pattern_of_file_names(files, tmp_path, capsys):
    """cmd and PowerShell hand `past/*.csv` over as it is typed."""
    out = str(tmp_path / "r.json")
    assert run(["fit", str(files["dir"] / "past" / "*.csv"), "-o", out, "--ref", files["ref"]]) == 0
    assert "from 12 batches" in capsys.readouterr().out
    one_file = [r for r in Gate.load(files["rules"]).describe() if "batch day" not in r]       # files carry no day
    assert [r[5:] for r in Gate.load(out).describe()] == [r[5:] for r in one_file]
    again = pd.read_csv(files["dir"] / "past" / "2024-01-08.csv", parse_dates=["invoice_time"])
    again["invoice_time"] += pd.Timedelta(days=40)
    again.to_csv(tmp_path / "again.csv", index=False)
    capsys.readouterr()
    assert run(["check", str(tmp_path / "again.csv"), "-r", out, "--ref", files["ref"]]) == 1
    assert "already seen in past batch 8" in capsys.readouterr().out          # the files were taken oldest first
    assert run(["fit", str(files["dir"] / "past" / "*.tsv"), "-o", out]) == 2
    assert "no file matches" in capsys.readouterr().err


def test_cli_fit_prints_how_each_column_was_read(files, tmp_path, capsys):
    assert run(["fit", str(files["dir"] / "hist.csv"), "--split-by", "invoice_time", "-o", str(tmp_path / "r.json"),
                "--ref", files["ref"]]) == 0
    out = capsys.readouterr().out
    assert re.match(r"\d+ rules learned from 12 batches", out.splitlines()[0])
    assert re.search(r"amounts:\s+net, tax, shipping, total\s*$", out, re.M) and re.search(r"keys:\s+order_id\s*$", out, re.M)
    hint = [l for l in out.splitlines() if "--numeric" in l]
    assert len(hint) == 1 and "order_id, store, exempt" in hint[0]


def test_cli_numeric_with_a_column_that_is_not_there_is_refused(files, tmp_path, capsys):
    out = tmp_path / "r.json"
    assert run(["fit", str(files["dir"] / "hist.csv"), "--split-by", "invoice_time", "-o", str(out), "--ref", files["ref"],
                "--numeric", "nett,total"]) == 2
    err = capsys.readouterr().err
    assert "nett" in err and "may be a bug" not in err and not out.exists()


def test_cli_day_may_carry_a_time(files):
    args = ["check", str(files["dir"] / "good.csv"), "-r", files["rules"], "--ref", files["ref"]]
    assert run(args + ["--day", "2024-02-01T06:00:00"]) == 0
    assert run(args + ["--day", "2024-02-01 23:30:00+00:00"]) == 0
    assert run(args + ["--day", "2024-02-02T06:00:00"]) == 1


def test_cli_reads_other_separators_decimal_marks_and_encodings(files, tmp_path, capsys):
    d, good, bad, hist = tmp_path, files["good"], files["bad"], files["hist"]
    good.to_csv(d / "good-semi.csv", index=False, sep=";", decimal=",")       # as Excel writes in much of Europe
    bad.to_csv(d / "bad-semi.csv", index=False, sep=";", decimal=",")
    hist.to_csv(d / "hist-semi.csv", index=False, sep=";", decimal=",")
    semi = ["--sep", ";", "--decimal", ","]
    rules = str(d / "semi.json")
    assert run(["fit", str(d / "hist-semi.csv"), "--split-by", "invoice_time", "-o", rules, "--ref", files["ref"]] + semi) == 0
    assert Gate.load(rules).describe() == Gate.load(files["rules"]).describe()
    assert run(["check", str(d / "good-semi.csv")] + common(files) + semi) == 0
    assert run(["check", str(d / "bad-semi.csv")] + common(files) + semi) == 1
    assert run(["check", str(d / "good-semi.csv")] + common(files, "--previous", str(d / "good-semi.csv")) + semi) == 1

    good.to_csv(d / "good.tsv", index=False, sep="\t")
    good.to_csv(d / "good-tabs.txt", index=False, sep="\t")
    assert run(["check", str(d / "good.tsv")] + common(files)) == 0                          # .tsv: tabs, unasked
    assert run(["check", str(d / "good-tabs.txt")] + common(files, "--sep", "tab")) == 0
    assert run(["check", str(d / "good-tabs.txt")] + common(files, "--sep", "\\t")) == 0     # backslash and t, as typed
    capsys.readouterr()

    assert run(["check", str(d / "good-semi.csv")] + common(files)) == 1                     # read with the wrong separator:
    shown = capsys.readouterr()                                                              # still blocked, and it says why
    assert shown.out.startswith("BLOCK") and "--sep" in shown.err

    accent = hist.assign(channel=hist["channel"].replace("web", "wéb"))
    accent.to_csv(d / "hist-latin1.csv", index=False, encoding="latin-1")
    good.assign(channel=good["channel"].replace("web", "wéb")).to_csv(d / "good-latin1.csv", index=False, encoding="latin-1")
    latin = str(d / "latin.json")
    fit = ["fit", str(d / "hist-latin1.csv"), "--split-by", "invoice_time", "-o", latin, "--ref", files["ref"]]
    assert run(fit) == 2
    err = capsys.readouterr().err
    assert "--encoding" in err and "may be a bug" not in err
    assert run(fit + ["--encoding", "latin-1"]) == 0
    check = ["check", str(d / "good-latin1.csv"), "-r", latin, "--ref", files["ref"], "--day", "2024-02-01"]
    assert run(check + ["--encoding", "latin-1"]) == 0
    assert run(check) == 2


def test_cli_a_file_of_no_bytes_is_an_empty_batch(files, tmp_path, capsys):
    (tmp_path / "nothing.csv").write_bytes(b"")
    report = tmp_path / "r.json"
    assert run(["check", str(tmp_path / "nothing.csv")] + common(files, "--report", str(report))) == 1
    assert capsys.readouterr().out.strip() == "BLOCK: the batch is empty"
    r = json.loads(report.read_text(encoding="utf-8"))
    assert r["verdict"] == "block" and r["reasons"] == ["the batch is empty"] and r["checked"]["rows"] == 0
    assert run(["fit", str(tmp_path / "nothing.csv"), "-o", str(tmp_path / "x.json")]) == 2  # nothing to learn from


def test_cli_messages_for_a_missing_parquet_reader_and_a_newer_rules_file(files, tmp_path, capsys, monkeypatch):
    d = json.loads(Path(files["rules"]).read_text(encoding="utf-8"))
    d["format"] = 99
    (tmp_path / "newer.json").write_text(json.dumps(d), encoding="utf-8")
    assert run(["check", str(files["dir"] / "good.csv"), "-r", str(tmp_path / "newer.json"), "--ref", files["ref"]]) == 2
    err = capsys.readouterr().err
    assert "newer" in err and "may be a bug" not in err

    def no_reader(*a, **k):                                                 # what pandas raises with no parquet reader
        raise ImportError("Unable to find a usable engine; tried using: 'pyarrow', 'fastparquet'.")
    monkeypatch.setattr(pd, "read_parquet", no_reader)
    (tmp_path / "today.parquet").write_bytes(b"PAR1")
    assert run(["check", str(tmp_path / "today.parquet")] + common(files)) == 2
    err = capsys.readouterr().err
    assert "batchgate[parquet]" in err and "may be a bug" not in err


# ---------------------------------------------------------------- found when the code of 0.4.0 was reviewed

def test_a_previous_batch_with_a_repeated_column_name_is_refused(gate, good):
    twice = pd.concat([good, good[["net"]]], axis=1)
    with pytest.raises(ValueError, match="column names"):
        gate.check(good, DAY, REFS, previous=twice)


def test_a_table_of_date_columns_only_has_no_rows_to_recognise():
    def stamps(day, seed):
        seconds = np.random.default_rng(seed).integers(0, 86400, 300)
        return pd.DataFrame({"seen_at": pd.Timestamp(day) + pd.to_timedelta(seconds, unit="s")})
    g = Gate.fit([(d, stamps(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))])
    assert "resend_hash" not in g.added                       # dates are left out, and nothing else is there
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)        # and the check does not stumble over it
        v = g.check(stamps("2024-02-01", 50), "2024-02-01", previous=stamps("2024-01-31", 49))
    assert not v.block


def test_cli_separator_of_two_characters_and_a_file_that_cannot_be_read(files, tmp_path, capsys):
    text = files["good"].to_csv(index=False, lineterminator="\n")
    (tmp_path / "good-bars.csv").write_text(text.replace(",", "||"), encoding="utf-8")
    assert run(["check", str(tmp_path / "good-bars.csv")] + common(files, "--sep", "||")) == 0
    (tmp_path / "blank-lines.csv").write_text("\n\n", encoding="utf-8")
    capsys.readouterr()
    assert run(["check", str(tmp_path / "blank-lines.csv")] + common(files)) == 2
    err = capsys.readouterr().err
    assert "blank-lines.csv" in err and "may be a bug" not in err      # it says which file


def test_cli_fit_counts_the_batches_it_learned_from(files, tmp_path, capsys):
    past = tmp_path / "past"
    past.mkdir()
    for p in sorted((files["dir"] / "past").glob("*.csv")):
        (past / p.name).write_bytes(p.read_bytes())
    (past / "2024-01-05.csv").write_bytes(b"")                 # one day's file came with nothing in it
    assert run(["fit", str(past / "*.csv"), "-o", str(tmp_path / "r.json"), "--ref", files["ref"]]) == 0
    shown = capsys.readouterr()
    assert "from 11 batches" in shown.out and "empty" in shown.err


def test_cli_a_query_changes_nothing_in_the_database(files, tmp_path, monkeypatch, capsys):
    pytest.importorskip("sqlalchemy")
    import sqlite3
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    files["good"].assign(invoice_time=files["good"]["invoice_time"].astype(str)).to_sql("good", con, index=False)
    con.commit()
    con.close()
    monkeypatch.setenv("BATCHGATE_TEST_DB2", "sqlite:///" + path.as_posix())
    db = ["--db-env", "BATCHGATE_TEST_DB2"]
    assert run(["check", "--sql", "delete from good"] + db + common(files)) == 2
    assert "may be a bug" not in capsys.readouterr().err
    assert run(["check", "--sql", "select * from good"] + db + common(files)) == 0     # every row is still there
    con = sqlite3.connect(path)
    assert con.execute("select count(*) from good").fetchone()[0] == len(files["good"])
    con.close()


# ---------------------------------------------------------------- the words

def test_readme_changelog_and_ci_say_what_changed():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "## When to fit again" in readme
    for word in ("--sep", "--encoding", "--version", "kinds="):
        assert word in readme, word
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    entry = log.split("## 0.4.0", 1)[1].split("\n## ", 1)[0]
    assert "\nFixed\n" in entry and "\nAdded\n" in entry and "sent again" in entry
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "sqlalchemy" in ci.lower() and '"3.14"' in ci
