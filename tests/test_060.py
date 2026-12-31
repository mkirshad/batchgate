"""0.6.0.

More friendly: the rows that broke a rule, as a file; a note with a count for a small break; a note when the rules
are old; a plain rule for a column that never changed; one plain warning for infinite values in history.

More mature: a drift log that no longer blocks growth (more rows than history is not drift, and neither are the
more different values that come with them), wider limits for a short history, row hashes for the last 90 past batches only, a test for sums per group,
and the rules files of 0.3.1, 0.4.0 and 0.5.0 giving the verdicts those versions gave.

Richer, all experimental and off unless asked for: row_count, audit, min_hold, not_after_day.
"""
import datetime
import importlib.util
import json
import re
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import batchgate
from batchgate import Gate
from batchgate import added as A
from batchgate import drift as D
from batchgate import gate as G
from batchgate import rules as R
from batchgate.cli import main, markdown
from test_gate import DAY, REFS, STORES, batch
from test_rules_050 import hist as sales_hist, sales

ROOT = Path(__file__).resolve().parents[1]
COMPAT = Path(__file__).resolve().parent / "data" / "compat"
SUM = "total = net + tax + shipping"
FIRST = ["batchgate_row", "batchgate_rules"]


def run(args):
    try:
        return main(args)
    except SystemExit as e:
        return e.code


def varied(days=30, lo=1900, hi=2100):
    """Thirty past batches that differ in size, as real ones do (1,900 to 2,100 rows)."""
    rng = np.random.default_rng(7)
    return [(d, batch(d, n=int(rng.integers(lo, hi + 1)), seed=i))
            for i, d in enumerate(pd.date_range("2024-01-01", periods=days))]


def texts(gate, kind=None):
    return [R.describe(r) for r in gate.rules if kind is None or r["type"] == kind]


def notes(v, source=None):
    return [b for b in v.breaks if b.level == "note" and (source is None or b.source == source)]


def named(v, level=None):
    return [b.rule for b in v.breaks if level is None or b.level == level]


def one(v, rule):
    found = [b for b in v.breaks if b.rule == rule]
    assert len(found) == 1, str(v)
    return found[0]


@pytest.fixture(scope="module")
def gate():
    return Gate.fit(varied(), refs=REFS)


# ================================================================ a note with a count for a small break

def test_a_few_bad_rows_are_noted_with_their_count(gate):
    """3 bad rows in 2,000 are 0.15%: under the limit of a slight break, and until 0.6.0 not shown at all."""
    d = batch(DAY, seed=500)
    d.loc[[10, 500, 1500], "total"] += 1.0
    v = gate.check(d, DAY, REFS)
    b = one(v, SUM)
    assert not v.block and v.reasons == []
    assert b.level == "note" and b.source == "rule" and b.rows == 3
    assert b.rate == pytest.approx(3 / 2000) and b.tolerance == 0.0 and b.floor is False
    assert "3 rows" in str(v)
    as_data = [x for x in v.to_dict()["breaks"] if x["rule"] == SUM][0]
    assert as_data["rows"] == 3 and type(as_data["rows"]) is int and as_data["level"] == "note"
    assert json.loads(json.dumps(v.to_dict())) == v.to_dict()


def test_clean_batches_get_no_such_note(gate):
    for i in range(10):
        v = gate.check(batch(DAY, seed=510 + i), DAY, REFS)
        assert not [b for b in v.breaks if b.source == "rule"], str(v)


def test_clear_and_slight_breaks_carry_their_row_count(gate):
    good = batch(DAY, seed=520)
    d = good.copy()
    d.loc[:299, "tax"] = 0.0
    hit = int((good.loc[:299, "tax"] != 0).sum())                # an exempt line had no tax to lose
    b = one(gate.check(d, DAY, REFS), SUM)
    assert b.level == "clear" and b.rows == hit and b.rate == pytest.approx(hit / 2000)
    d = good.copy()
    d.loc[[1, 2, 3, 4, 5, 6], "total"] += 1.0                     # 0.3%: a slight break
    b = one(gate.check(d, DAY, REFS), SUM)
    assert b.level == "slight" and b.rows == 6


def test_a_break_that_is_not_about_rows_has_no_row_count(gate):
    v = gate.check(batch(DAY, seed=521).drop(columns=["tax"]), DAY, REFS)
    assert v.block and all(b.rows is None for b in v.breaks if "(column missing)" in b.rule)
    assert all(x["rows"] is None for x in v.to_dict()["breaks"] if "(column missing)" in x["rule"])


def test_at_most_five_small_breaks_are_listed_and_the_rest_are_counted(gate):
    d = batch(DAY, seed=530)
    for c in ("store", "exempt"):
        d[c] = d[c].astype(float)                                 # a whole-number column with an empty cell
    for c in ("net", "tax", "shipping", "total", "channel", "region", "store", "exempt"):
        d.loc[3, c] = np.nan                                      # one empty cell in each of eight columns
    v = gate.check(d, DAY, REFS)
    small = [b for b in notes(v, "rule") if b.rows is not None]
    rest = [b for b in notes(v, "rule") if b.rows is None]
    assert not v.block, str(v)
    assert len(small) == 5 and all(b.rows == 1 for b in small)
    assert len(rest) == 1 and re.match(r"\d+ more rules? a little over", rest[0].rule), rest
    assert int(rest[0].rule.split()[0]) == 3                      # eight "never empty" rules, each with one row


def test_the_five_small_breaks_listed_are_the_largest_and_the_last_line_has_no_rate(gate):
    d = batch(DAY, seed=531)
    for c in ("store", "exempt"):
        d[c] = d[c].astype(float)
    cells = {"net": 1, "tax": 3, "shipping": 1, "total": 2, "channel": 3, "region": 1, "store": 2, "exempt": 3}
    for c, k in cells.items():
        d.loc[d.index[10:10 + k], c] = np.nan
    v = gate.check(d, DAY, REFS)
    small = [b for b in notes(v, "rule") if b.rows is not None]
    assert [b.rows for b in small] == [3, 3, 3, 2, 2], str(v)
    assert [b.rule for b in small[:3]] == ["%s never empty" % c for c in ("channel", "exempt", "tax")]   # ties: rule order
    last = [ln for ln in str(v).splitlines() if "a little over their history" in ln]
    assert len(last) == 1 and "%" not in last[0] and "history at most" not in last[0], last
    row = [ln for ln in markdown(v.to_dict()).splitlines() if "a little over their history" in ln]
    assert len(row) == 1 and "%" not in row[0], row


def test_a_small_break_never_blocks_even_when_drift_is_unusual():
    """A slight break blocks while drift is unusual. A note does not: it is under the limit of a slight break."""
    g = Gate.fit(varied(), refs=REFS)
    d = batch(DAY, n=1700, seed=531)                              # fewer rows than any past batch: drift is unusual
    d.loc[[10, 11], "total"] += 1.0
    v = g.check(d, DAY, REFS)
    assert v.drift_z > g.drift_warn and one(v, SUM).level == "note"
    assert not v.block, str(v)


# ================================================================ the rows that broke a rule

def test_bad_rows_are_the_rows_that_broke_a_rule_with_the_rules_they_broke(gate):
    good = batch(DAY, seed=540)
    d = good.copy()
    d.loc[:99, "tax"] = 0.0
    d.loc[50:149, "store"] = 999
    before = d.copy()
    out = gate.bad_rows(d, DAY, REFS)
    lost_tax = {i + 1 for i in np.flatnonzero((good["tax"] != 0).to_numpy()[:100])}
    want = sorted(lost_tax | set(range(51, 151)))                 # 1 is the batch's first row
    assert list(out.columns) == FIRST + list(d.columns)
    assert out["batchgate_row"].tolist() == want
    by_row = dict(zip(out["batchgate_row"], out["batchgate_rules"]))
    for row in want:
        said = by_row[row].split(" | ")
        assert (SUM in said) == (row in lost_tax) and ("store in stores" in said) == (row >= 51), (row, said)
        assert said == sorted(said, key=texts(gate).index)        # in the order of `show`
    got = out.drop(columns=FIRST).reset_index(drop=True)
    assert got.equals(d.iloc[[r - 1 for r in want]].reset_index(drop=True))
    assert d.equals(before)                                       # the caller's batch is left as it was


def test_bad_rows_of_a_clean_batch_and_of_an_empty_one(gate):
    d = batch(DAY, seed=541)
    for df in (d, d.iloc[:0]):
        out = gate.bad_rows(df, DAY, REFS)
        assert len(out) == 0 and list(out.columns) == FIRST + list(d.columns)


def test_bad_rows_keep_the_values_as_they_were_given(gate):
    """A CSV file gives dates as text; a cell that is not a number is listed as it was written."""
    d = batch(DAY, seed=542)
    d["invoice_time"] = d["invoice_time"].astype(str)
    d["net"] = d["net"].astype(object)
    d.loc[5, "net"] = "n/a"
    v = gate.check(d, DAY, REFS)
    assert one(v, "net holds numbers").level == "note" and one(v, "net holds numbers").rows == 1
    out = gate.bad_rows(d, DAY, REFS)
    row = out[out["batchgate_row"] == 6].iloc[0]
    assert row["net"] == "n/a" and "net holds numbers" in row["batchgate_rules"].split(" | ")
    assert isinstance(row["invoice_time"], str)


def test_bad_rows_list_the_rows_the_rate_counts(gate):
    """A repeated key: the later copy is the row that breaks the rule, as the rate counts it."""
    d = batch(DAY, seed=543)
    d.loc[7, "order_id"] = d.loc[3, "order_id"]
    v = gate.check(d, DAY, REFS)
    assert one(v, "order_id has no repeated values").rows == 1
    out = gate.bad_rows(d, DAY, REFS)
    assert out["batchgate_row"].tolist() == [8] and out["batchgate_rules"].tolist() == ["order_id has no repeated values"]


def test_bad_rows_can_be_capped(gate):
    d = batch(DAY, seed=544)
    d["total"] += 1.0
    assert len(gate.bad_rows(d, DAY, REFS, max_rows=None)) == 2000
    assert gate.bad_rows(d, DAY, REFS, max_rows=10)["batchgate_row"].tolist() == list(range(1, 11))
    assert len(gate.bad_rows(d, DAY, REFS)) == 2000               # the default cap is far above this
    for wrong in (-5, 2.5, "10", True):
        with pytest.raises(ValueError, match="max_rows"):
            gate.bad_rows(d, DAY, REFS, max_rows=wrong)
    assert len(gate.bad_rows(d, DAY, REFS, max_rows=0)) == 0
    lost = gate.bad_rows(d.drop(columns=["tax"]), DAY, REFS)      # a missing column has no rows to list
    assert SUM not in " | ".join(lost["batchgate_rules"])


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """History, a good batch, a bad one and frozen rules, as files."""
    d = tmp_path_factory.mktemp("six")
    hist = pd.concat([batch(day, n=500, seed=i) for i, day in enumerate(pd.date_range("2024-01-01", periods=12))])
    hist.to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    good = batch("2024-02-01", n=500, seed=99)
    good.to_csv(d / "good.csv", index=False)
    bad = good.copy()
    bad.loc[:150, "tax"] = 0.0
    bad.to_csv(d / "bad.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    assert main(["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "-o", str(d / "rules.json"), "--ref", ref]) == 0
    return {"dir": d, "ref": ref, "rules": str(d / "rules.json"), "good": str(d / "good.csv"), "bad": str(d / "bad.csv"),
            "hist": str(d / "hist.csv"), "frames": {"good": good, "bad": bad, "hist": hist},
            "common": ["-r", str(d / "rules.json"), "--ref", ref, "--day", "2024-02-01"]}


def test_cli_bad_rows_writes_the_rows_as_csv(files, tmp_path, capsys):
    out = tmp_path / "deep" / "rows.csv"                          # the folder is made
    hit = int((files["frames"]["good"].loc[:150, "tax"] != 0).sum())
    assert run(["check", files["bad"]] + files["common"] + ["--bad-rows", str(out)]) == 1
    said = capsys.readouterr().out
    assert said.startswith("BLOCK") and re.search(r"\b%d broken rows written to " % hit, said), said
    rows = pd.read_csv(out, dtype=str)
    given = pd.read_csv(files["bad"], dtype=str)
    assert list(rows.columns) == FIRST + list(given.columns) and len(rows) == hit
    at = rows["batchgate_row"].astype(int) - 1
    assert rows["order_id"].tolist() == given["order_id"].iloc[at].tolist()
    assert rows["invoice_time"].tolist() == given["invoice_time"].iloc[at].tolist()     # the text of the file
    assert (rows["batchgate_rules"] == SUM).all()


def test_cli_bad_rows_of_a_good_batch_is_a_file_with_a_header_only(files, tmp_path, capsys):
    out = tmp_path / "rows.csv"
    assert run(["check", files["good"]] + files["common"] + ["--bad-rows", str(out)]) == 0
    said = capsys.readouterr().out
    assert said.startswith("PASS") and re.search(r"\b0 broken rows written to ", said), said
    assert list(pd.read_csv(out).columns)[:2] == FIRST and len(pd.read_csv(out)) == 0


def test_cli_bad_rows_writes_the_first_10_000_and_says_how_many_there_were(files, tmp_path, capsys):
    many = batch("2024-02-01", n=12000, seed=98)
    many["total"] += 1.0
    many.to_csv(tmp_path / "many.csv", index=False)
    out = tmp_path / "rows.csv"
    assert run(["check", str(tmp_path / "many.csv")] + files["common"] + ["--bad-rows", str(out)]) == 1
    said = capsys.readouterr().out
    assert "the first 10,000 of 12,000 broken rows" in said, said
    rows = pd.read_csv(out, usecols=["batchgate_row"])
    assert len(rows) == 10000 and rows["batchgate_row"].tolist() == list(range(1, 10001))


def test_cli_bad_rows_that_cannot_be_written_is_refused_before_any_verdict(files, tmp_path, capsys):
    """Until this was fixed the verdict was printed, and then the exit code and the report said "error"."""
    same = tmp_path / "batch.csv"
    files["frames"]["bad"].to_csv(same, index=False)
    before = same.read_bytes()
    assert run(["check", str(same)] + files["common"] + ["--bad-rows", str(same)]) == 2
    io = capsys.readouterr()
    assert "--bad-rows" in io.err and "BLOCK" not in io.out and "PASS" not in io.out
    assert same.read_bytes() == before                            # the batch was not written over
    taken = files["frames"]["good"].assign(batchgate_row=1)
    taken.to_csv(tmp_path / "taken.csv", index=False)
    report = tmp_path / "out.json"
    code = run(["check", str(tmp_path / "taken.csv")] + files["common"] + ["--bad-rows", str(tmp_path / "rows.csv"),
                                                                        "--report", str(report)])
    io = capsys.readouterr()
    assert code == 2 and "batchgate_row" in io.err and "PASS" not in io.out and "BLOCK" not in io.out, io
    assert json.loads(report.read_text(encoding="utf-8"))["verdict"] == "error"
    assert not (tmp_path / "rows.csv").exists()
    assert run(["check", str(tmp_path / "taken.csv")] + files["common"]) == 0       # without --bad-rows the name is free
    capsys.readouterr()


def test_cli_bad_rows_may_not_be_another_file_of_the_run(files, tmp_path, capsys):
    (tmp_path / "sub").mkdir()
    batch_file = tmp_path / "batch.csv"
    files["frames"]["bad"].to_csv(batch_file, index=False)
    stores = tmp_path / "stores.csv"
    pd.DataFrame({"id": STORES}).to_csv(stores, index=False)
    prev = tmp_path / "prev.csv"
    files["frames"]["good"].to_csv(prev, index=False)
    common = ["-r", files["rules"], "--ref", "stores=%s:id" % stores, "--day", "2024-02-01", "--previous", str(prev)]
    kept = {f: f.read_bytes() for f in (batch_file, stores, prev)}
    for target in (tmp_path / "sub" / ".." / "batch.csv", stores, prev):       # the batch by another spelling, a ref, the previous
        assert run(["check", str(batch_file)] + common + ["--bad-rows", str(target)]) == 2, target
        io = capsys.readouterr()
        assert "--bad-rows" in io.err and "BLOCK" not in io.out, io
    assert all(f.read_bytes() == b for f, b in kept.items())
    assert run(["check", str(batch_file)] + common + ["--bad-rows", str(tmp_path / "rows.csv")]) == 1      # and the run is sound


def test_cli_bad_rows_that_fail_while_writing_do_not_change_the_verdict(files, tmp_path, capsys):
    folder = tmp_path / "taken.csv"
    folder.mkdir()                                                # a folder of that name: it cannot be written as a file
    report = tmp_path / "out.json"
    for name, code, verdict in (("bad", 1, "block"), ("good", 0, "pass")):
        assert run(["check", files[name]] + files["common"] + ["--bad-rows", str(folder), "--report", str(report)]) == code
        io = capsys.readouterr()
        assert io.out.startswith(verdict.upper()) and "bad rows could not be written" in io.err, io
        assert json.loads(report.read_text(encoding="utf-8"))["verdict"] == verdict


def test_cli_report_may_not_be_the_rules_file_or_the_batch(files, tmp_path, capsys):
    """Until 0.6.0 `--report rules.json` wrote the report over the rules."""
    rules = tmp_path / "rules.json"
    rules.write_bytes(Path(files["rules"]).read_bytes())
    before = rules.read_bytes()
    common = ["-r", str(rules), "--ref", files["ref"], "--day", "2024-02-01"]
    assert run(["check", files["bad"]] + common + ["--report", str(rules)]) == 2
    io = capsys.readouterr()
    assert "--report" in io.err and "BLOCK" not in io.out and rules.read_bytes() == before
    assert run(["check", files["bad"]] + common + ["--report", str(tmp_path / "x" / ".." / "rules.json")]) == 2
    capsys.readouterr()
    assert rules.read_bytes() == before
    as_json = tmp_path / "batch.json"                             # a report path can be the batch only when that is JSON
    files["frames"]["bad"].to_json(as_json, orient="records", date_format="iso")
    kept = as_json.read_bytes()
    code = run(["check", str(as_json)] + common + ["--report", str(as_json)])
    assert code == 2 and "--report" in capsys.readouterr().err and as_json.read_bytes() == kept


def test_cli_bad_rows_must_end_in_csv_and_is_refused_before_the_batch_is_read(files, tmp_path, capsys):
    assert run(["check", str(tmp_path / "not-there.csv")] + files["common"] + ["--bad-rows", str(tmp_path / "rows.txt")]) == 2
    err = capsys.readouterr().err
    assert "--bad-rows" in err and ".csv" in err and "not-there" not in err


# ================================================================ a note when the rules are old

def age_notes(v):
    return [b for b in notes(v, "batch") if re.search(r"\d+ days", b.rule)]


def test_fit_records_when_and_from_what_it_learned(gate, tmp_path):
    assert gate.fitted == {"on": datetime.date.today().isoformat(), "batches": 30,
                           "first_day": "2024-01-01", "last_day": "2024-01-30"}
    assert gate.to_dict()["fitted"] == gate.fitted
    gate.save(tmp_path / "r.json")
    assert Gate.load(tmp_path / "r.json").fitted == gate.fitted
    no_days = Gate.fit([df for _, df in varied()], refs=REFS)
    assert no_days.fitted["first_day"] is None and no_days.fitted["last_day"] is None and no_days.fitted["batches"] == 30


def test_old_rules_are_noted_by_the_day_of_the_batch(gate):
    """History ends on 30 January. More than 90 days later every batch carries a note, and no batch is blocked by it."""
    for day, want in (("2024-02-10", None), ("2024-04-29", None), ("2024-04-30", 91), ("2024-06-01", 123)):
        v = gate.check(batch(day, seed=550), day, REFS)
        said = age_notes(v)
        assert not v.block, str(v)
        if want is None:
            assert not said, (day, said)
        else:
            assert len(said) == 1 and "%d days" % want in said[0].rule and "2024-01-30" in said[0].rule, (day, said)
            assert "fit again" in said[0].rule and said[0].rows is None
    assert not age_notes(gate.check(batch("2023-06-01", seed=551), "2023-06-01", REFS))     # an older batch: no note


def test_without_a_day_the_age_is_counted_from_the_day_of_fitting(gate, monkeypatch):
    d = batch(DAY, seed=552)
    no_days = Gate.fit([df for _, df in varied()], refs=REFS)     # fitted today, from history without days
    assert not age_notes(gate.check(d, None, REFS))
    monkeypatch.setattr(G, "_today", lambda: datetime.date.today() + datetime.timedelta(days=200))
    said = age_notes(gate.check(d, None, REFS))
    assert len(said) == 1 and "200 days" in said[0].rule
    assert not age_notes(gate.check(d, DAY, REFS))                # a day is given: the batch's day decides, not the clock
    assert len(age_notes(no_days.check(d, DAY, REFS))) == 1       # history without days: the clock is all there is


def test_a_rules_file_from_before_0_6_has_no_age(monkeypatch):
    g = Gate.load(COMPAT / "rules-0.5.0.json")
    assert g.fitted == {}
    monkeypatch.setattr(G, "_today", lambda: datetime.date(2040, 1, 1))
    cs = compat_cases()
    assert not age_notes(g.check(cs["good"], "2040-01-01", COMPAT_REFS)) and not age_notes(g.check(cs["good"], None, COMPAT_REFS))


SOUND = {"on": "2024-01-30", "batches": 30, "first_day": "2024-01-01", "last_day": "2024-01-30"}


@pytest.mark.parametrize("fitted", [
    {"batches": 5}, {"on": "garbage", "batches": 30}, {"on": None}, {"on": "2024-01-30", "last_day": "garbage"},
    "2024-01-30", [], dict(SOUND, last_day="garbage"), dict(SOUND, first_day="garbage"), dict(SOUND, batches="many"),
    dict(SOUND, batches=True), dict(SOUND, batches=-3), dict(SOUND, batches=2.5), dict(SOUND, on="20240130"),
    dict(SOUND, last_day="2024-W02-5"), dict(SOUND, on="2024-01-30T10:00:00"), dict(SOUND, first_day=None),
    {"on": "2024-01-30", "batches": 30, "last_day": "2024-01-30"}])
def test_a_fitted_block_that_cannot_be_read_gives_no_age_note_and_no_crash(gate, fitted, tmp_path, capsys):
    d = gate.to_dict()
    d["fitted"] = fitted
    (tmp_path / "r.json").write_text(json.dumps(d), encoding="utf-8")
    g = Gate.load(tmp_path / "r.json")
    v = g.check(batch(DAY, seed=553), DAY, REFS)
    assert not v.block and not age_notes(v), str(v)
    assert not age_notes(g.check(batch("2025-06-01", seed=554), "2025-06-01", REFS))     # a year on: still no note
    assert run(["info", str(tmp_path / "r.json")]) == 0
    io = capsys.readouterr()
    assert "fitted: unreadable" in io.out and "Traceback" not in io.err and "may be a bug" not in io.err


def test_a_sound_fitted_block_is_read(gate, tmp_path, capsys):
    d = gate.to_dict()
    for fitted, line in ((SOUND, "fitted: 2024-01-30 on 30 batches, 2024-01-01 to 2024-01-30"),
                         ({"on": "2024-01-30", "batches": 1, "first_day": None, "last_day": None}, "fitted: 2024-01-30 on 1 batch")):
        d["fitted"] = fitted
        (tmp_path / "r.json").write_text(json.dumps(d), encoding="utf-8")
        assert Gate.load(tmp_path / "r.json").fitted == fitted
        assert run(["info", str(tmp_path / "r.json")]) == 0
        assert line in capsys.readouterr().out.splitlines()


def test_info_says_when_the_rules_were_fitted(files, capsys):
    assert run(["info", files["rules"]]) == 0
    out = capsys.readouterr().out
    line = [ln for ln in out.splitlines() if ln.startswith("fitted")]
    assert len(line) == 1 and datetime.date.today().isoformat() in line[0] and "12 batches" in line[0], out
    assert "invoice_time" not in out and "order_id" not in out and "channel" not in out     # no column names, as before


# ================================================================ a column that never changed

def rated(day, seed, rate=0.175, n=2000):
    d = batch(day, n=n, seed=seed)
    d["rate"] = rate
    return d


def rated_gate(rate=0.175, **kw):
    kw["skip"] = list(kw.get("skip", ())) + ["presence"]           # since 0.8.0 a default check; these tests are about a rule
    return Gate.fit([(d, rated(d, i, rate)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS, **kw)


@pytest.mark.parametrize("rate", [0.175, 0.25, 283.55])
def test_a_column_that_never_changed_has_a_rule_with_a_plain_text(rate):
    """Until 0.6.0 this was decided by an accident of rounding: 0.175 changed was blocked with a drift of 5e13, and
    0.25 changed on every row passed."""
    g = rated_gate(rate)
    text = "rate is always %s" % rate
    assert texts(g, "constant") == [text]
    rule = [r for r in g.rules if r["type"] == "constant"][0]
    assert rule["a"] == "rate" and rule["v"] == rate and rule["hist_max"] == 0.0
    for i in range(5):
        v = g.check(rated(DAY, 560 + i, rate), DAY, REFS)
        assert not v.block and not v.breaks and v.drift_z < 50, str(v)
    v = g.check(rated(DAY, 570, rate * 1.02), DAY, REFS)
    b = one(v, text)
    assert v.block and v.reasons == ["1 rule(s) clearly broken"], str(v)     # and no drift of 5e13
    assert b.level == "clear" and b.rate == 1.0 and b.rows == 2000 and v.drift_z < 50


def test_a_constant_read_with_less_precision_is_the_same_value_and_a_small_change_is_not():
    """A float32 column (as a Parquet file may hold) gives 0.175 as 0.17499999702: not another value."""
    g = rated_gate()
    d = rated(DAY, 573)
    d["rate"] = d["rate"].astype("float32")
    v = g.check(d, DAY, REFS)
    assert not v.block and not [b for b in v.breaks if "rate" in b.rule], str(v)
    v = g.check(rated(DAY, 574, 0.175 * (1 + 1e-5)), DAY, REFS)   # one part in 100,000 is another value
    assert v.block and one(v, "rate is always 0.175").rows == 2000
    large = rated_gate(15000.5)
    assert large.check(rated(DAY, 577, 15000.51), DAY, REFS).block           # a cent on fifteen thousand is another value
    as32 = rated(DAY, 578, 15000.5)
    as32["rate"] = as32["rate"].astype("float32")
    assert not large.check(as32, DAY, REFS).block
    zero = rated_gate(0.0, kinds={"rate": "numeric"})             # a column of 0.0 is read as a code unless told
    assert texts(zero, "constant") == ["rate is always 0"]
    assert not zero.check(rated(DAY, 579, 0.0), DAY, REFS).breaks
    assert zero.check(rated(DAY, 580, 0.01), DAY, REFS).block
    tiny = rated_gate(1.5e-12)
    assert not tiny.check(rated(DAY, 575, 1.5e-12), DAY, REFS).block
    assert tiny.check(rated(DAY, 576, 3e-12), DAY, REFS).block    # a very small constant is still told from its double


def test_a_few_rows_of_a_constant_column_changed_is_a_note(tmp_path):
    g = rated_gate()
    d = rated(DAY, 571)
    d.loc[[4, 5, 6], "rate"] = 0.2
    d.loc[[7, 8], "rate"] = np.nan                                # an empty cell is not another value
    v = g.check(d, DAY, REFS)
    assert not v.block and one(v, "rate is always 0.175").rows == 3 and one(v, "rate is always 0.175").level == "note"
    rows = g.bad_rows(d, DAY, REFS)
    assert rows["batchgate_row"].tolist() == [5, 6, 7, 8, 9]
    assert rows["batchgate_rules"].tolist() == ["rate is always 0.175"] * 3 + ["rate never empty"] * 2
    g.save(tmp_path / "r.json")
    again = Gate.load(tmp_path / "r.json")
    assert texts(again, "constant") == ["rate is always 0.175"] and str(again.check(d, DAY, REFS)) == str(v)


def test_constant_is_a_default_kind_that_comes_last_and_can_be_skipped():
    assert R.KINDS[-1] == "constant" and "constant" not in R.EXPERIMENTAL
    g = rated_gate(add=["non_negative"])
    kinds = [r["type"] for r in g.rules]
    assert kinds.index("constant") > max(i for i, k in enumerate(kinds) if k in R.KINDS[:-1])
    assert kinds.index("constant") < kinds.index("non_negative")  # experimental kinds stay after every default kind
    off = rated_gate(skip=["constant"])
    assert not texts(off, "constant")
    v = off.check(rated(DAY, 572, 0.2), DAY, REFS)
    assert not any("rate" in r for r in v.reasons), str(v)        # and the accident is gone as well


def test_only_an_amount_that_took_one_value_in_all_of_history_is_constant():
    h = [(d, rated(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    for _, df in h:
        df["whole"] = 17.0                                        # a whole number: a code, with its own kind of rule
        df["two"] = np.where(np.arange(len(df)) % 2 == 0, 0.175, 0.2)
        df["rare"] = np.nan                                       # nearly always empty: 5 values say too little
        df.loc[df.index[:5], "rare"] = 0.175
        df.loc[df.index[:20], "rate"] = np.nan                    # empty cells do not make a second value
    g = Gate.fit(h, refs=REFS)
    assert texts(g, "constant") == ["rate is always 0.175"]
    assert "whole in its 1 known values" in texts(g, "domain")


# ================================================================ infinite values in history

def weighed(day, seed, n=2000):
    d = batch(day, n=n, seed=seed)
    d["weight"] = np.random.default_rng(seed + 900).gamma(3.0, 2.0, len(d)).round(3)
    return d


def test_infinite_values_in_history_give_one_plain_warning_and_do_not_blind_the_drift_log():
    """Until 0.6.0 numpy's own warnings leaked out of fit, and the mean of that column was never watched again."""
    h = [(d, weighed(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    h[3][1].loc[5, "weight"] = np.inf
    h[9][1].loc[6, "weight"] = -np.inf
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        g = Gate.fit(h, refs=REFS)
    assert not [w for w in seen if issubclass(w.category, RuntimeWarning)], [str(w.message) for w in seen]
    said = [w for w in seen if "infinite" in str(w.message)]
    assert len(said) == 1 and issubclass(said[0].category, UserWarning) and "weight" in str(said[0].message)
    assert "net" not in str(said[0].message)
    for m in ("weight.mean", "weight.sd"):
        assert np.isfinite(g.drift.mu[m]) and g.drift.sd[m] > 0, m
    for i in range(5):
        assert not g.check(weighed(DAY, 580 + i), DAY, REFS).block
    heavy = weighed(DAY, 590)
    heavy["weight"] *= 50
    v = g.check(heavy, DAY, REFS)
    assert v.block and any("extreme drift" in r and "weight" in r for r in v.reasons), str(v)


# ================================================================ the drift log: growth is not a fault

def test_the_drift_log_of_a_new_fit_says_its_form_and_what_history_held(gate):
    d = gate.to_dict()["drift"]
    assert d["form"] == 2 and d["batches"] == 30
    assert d["rows_min"] == min(len(df) for _, df in varied()) and d["rows_max"] == max(len(df) for _, df in varied())
    for amount in ("net", "tax", "shipping", "total"):
        assert all(amount + m in d["mu"] for m in (".distinct", ".mean", ".sd", ".complete"))
    for code in ("store", "region", "channel", "exempt"):
        assert code + ".distinct" in d["mu"]
    assert "rows" in d["mu"]


def test_more_rows_bring_more_different_values_and_that_is_not_drift_either(gate):
    """Measured on four real data sets before release: taking the count of different amounts out of the drift log
    lost faults it used to catch (amounts in another unit on a tenth of the rows, half the rows missing). So the
    count stays, and only its rise is left out when the batch has more rows than any past batch."""
    big = pd.concat([batch(DAY, seed=600 + i) for i in range(3)], ignore_index=True)
    z = gate.drift.zscores(big)
    counts = [m for m in z.index if m.endswith(".distinct")]
    assert len(counts) == 8 and z[counts].max() < 3 and z["rows"] == 0
    rounded = batch(DAY, seed=630)
    rounded["net"] = rounded["net"].round(-1)                     # far fewer different amounts in the usual rows
    z = gate.drift.zscores(rounded)
    assert z["net.distinct"] > 8 and z.idxmax() == "net.distinct"
    big["net"] = big["net"].round(-1)                             # and in three times the rows: a fall is a fall
    assert gate.drift.zscores(big)["net.distinct"] > 8


def test_a_batch_the_size_of_a_past_peak_day_is_not_drift():
    """Found in the second review: with one day of 6,000 rows in history, a clean batch of 5,000 was blocked on the
    count of different amounts and one of 6,001 passed. A count above its mean is judged as if the batch had the
    usual rows."""
    h = varied()
    h[20] = (h[20][0], pd.concat([batch(h[20][0], seed=590 + i) for i in range(3)], ignore_index=True))
    g = Gate.fit(h, refs=REFS)
    assert g.drift.rows_max == 6000
    for n in (2300, 3000, 4000, 5000, 5900, 6001, 9000):
        v = g.check(batch(DAY, n=n, seed=592), DAY, REFS)
        assert not v.block and v.drift_z < g.drift_warn, (n, str(v))
    v = g.check(batch(DAY, n=700, seed=593), DAY, REFS)
    assert v.drift_z > g.drift_warn                               # far fewer rows than usual still shows


def sold(day, seed, n=300):
    """Sales of 250 products: a batch of 300 rows shows about 175 of them, a larger batch shows more."""
    rng = np.random.default_rng(seed)
    return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                         "id": np.arange(n) + seed * 100000, "product": ["P%03d" % i for i in rng.integers(0, 250, n)],
                         "amount": rng.gamma(2.0, 40.0, n).round(2)})


def test_growth_does_not_block_through_a_code_column_seen_in_part():
    """Found in review: with a code column that a batch shows only in part, twice the rows was blocked 5 times in 5
    on the count of different products."""
    g = Gate.fit([(d, sold(d, i, n=int(np.random.default_rng(i + 900).integers(280, 321))))
                  for i, d in enumerate(pd.date_range("2024-01-01", periods=30))])
    assert g.to_dict()["kinds"]["product"] == "code" and 150 < g.drift.mu["product.distinct"] < 200
    for n in (450, 600, 900):
        for seed in range(5):
            v = g.check(sold(DAY, 700 + seed, n), DAY)
            assert not v.block and v.drift_z < g.drift_warn, (n, str(v))
            assert [b for b in notes(v, "batch") if "more rows" in b.rule]
    assert g.check(sold(DAY, 710, 150), DAY).block               # half the rows is still seen
    wide = sold(DAY, 711, 330)                                    # a few more rows, and products never seen before
    wide["product"] = ["Q%04d" % i for i in np.random.default_rng(5).integers(0, 5000, len(wide))]
    v = g.check(wide, DAY)
    assert v.drift_metric == "product.distinct" and v.drift_z > g.drift_block, str(v)


def test_more_rows_than_history_is_noted_and_is_not_drift(gate):
    big = pd.concat([batch(DAY, seed=600 + i) for i in range(3)], ignore_index=True)     # 6,000 clean rows
    v = gate.check(big, DAY, REFS)
    said = [b for b in notes(v, "batch") if "more rows" in b.rule]
    assert not v.block and v.reasons == [], str(v)
    assert len(said) == 1 and "6,000" in said[0].rule and "%s" % format(gate.to_dict()["drift"]["rows_max"], ",") in said[0].rule
    assert v.drift_metric != "rows" and v.drift_z < gate.drift_block
    row = [ln for ln in markdown(v.to_dict()).splitlines() if "more rows than any past batch" in ln]
    assert len(row) == 1 and "%" not in row[0], row               # a note about the batch has no rate to print
    inside = gate.check(batch(DAY, n=2050, seed=604), DAY, REFS)  # within what history saw: nothing to say
    assert not [b for b in notes(inside, "batch") if "rows" in b.rule]


def test_growth_week_after_week_does_not_block(gate):
    """1.5% more rows a week blocked every clean batch from week 9 until 0.6.0 (on rows, then on total.distinct)."""
    for week, n in enumerate([2150, 2300, 2400, 2800, 3400, 4200]):
        v = gate.check(batch(DAY, n=n, seed=610 + week), DAY, REFS)
        assert not v.block, (n, str(v))


def test_growth_does_not_turn_a_slight_break_into_a_block(gate):
    d = batch(DAY, n=3400, seed=616)
    d.loc[d.index[:12], "total"] += 1.0                           # 0.35%: a slight break, and calm drift
    v = gate.check(d, DAY, REFS)
    assert one(v, SUM).level == "slight"
    assert v.block == (v.drift_z > gate.drift_warn) and v.drift_metric != "rows"


def test_the_row_count_is_judged_below_the_mean_of_history_and_not_above_it(gate):
    mean = gate.drift.mu["rows"]
    assert gate.drift.rows_min < 1950 < mean < 2050
    assert gate.drift.zscores(batch(DAY, n=1950, seed=632))["rows"] == pytest.approx((mean - 1950) / gate.drift.sd["rows"])
    assert gate.drift.zscores(batch(DAY, n=2050, seed=633))["rows"] == 0
    lacking = pd.concat([batch(DAY, seed=634 + i) for i in range(2)], ignore_index=True).drop(columns=["shipping"])
    z = gate.drift.zscores(lacking)                               # a larger batch that lacks a column: no crash
    assert z["rows"] == 0 and z["net.distinct"] < 3


def test_a_count_above_its_mean_in_a_larger_batch_is_judged_per_usual_row():
    g = Gate.fit([(d, sold(d, i, n=int(np.random.default_rng(i + 900).integers(280, 321))))
                  for i, d in enumerate(pd.date_range("2024-01-01", periods=30))])
    wide = sold(DAY, 712, 330)
    wide["product"] = ["Q%04d" % i for i in np.random.default_rng(6).integers(0, 5000, len(wide))]
    mu, sd = g.drift.mu, g.drift.sd
    want = (wide["product"].nunique() * mu["rows"] / 330 - mu["product.distinct"]) / sd["product.distinct"]
    assert sd["product.distinct"] > 1 and g.drift.zscores(wide)["product.distinct"] == pytest.approx(want)


def test_far_fewer_rows_than_history_is_still_drift(gate):
    v = gate.check(batch(DAY, n=1000, seed=620), DAY, REFS)
    assert v.block and any("extreme drift" in r for r in v.reasons), str(v)
    assert gate.drift.zscores(batch(DAY, n=1000, seed=620))["rows"] > 8
    assert not gate.check(batch(DAY, n=1890, seed=621), DAY, REFS).block


def test_a_feed_with_the_same_row_count_every_day_still_sees_rows_go_missing():
    """Every past batch has exactly 2,000 rows, so the row count has no spread to measure against: until 0.6.0 it
    was not judged at all, and with a spread of one or two rows a batch 1% smaller was blocked. Now the row count is
    judged as if it had moved by at least 1% of its mean, however steady it was."""
    assert D.ROWS_SPREAD == 0.01
    g = Gate.fit([(d, batch(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS)
    assert g.to_dict()["drift"]["sd"]["rows"] == pytest.approx(20.0)
    assert g.drift.zscores(batch(DAY, n=1000, seed=622))["rows"] == pytest.approx(50.0)
    assert g.check(batch(DAY, n=1000, seed=622), DAY, REFS).block
    assert g.check(batch(DAY, seed=623).iloc[:60], DAY, REFS).block
    d = g.to_dict()["drift"]
    for amount in ("net", "total"):                               # a count that moved a little: the same floor
        assert d["sd"][amount + ".distinct"] == pytest.approx(0.01 * d["mu"][amount + ".distinct"])
    for n in (1940, 1900):                                        # 3% and 5% short: not a block on its own
        assert not g.check(batch(DAY, n=n, seed=627), DAY, REFS).block, n
    only_codes = [(d, df.drop(columns=["net", "tax", "shipping", "total"])) for d, df in
                  [(d, batch(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]]
    v = Gate.fit(only_codes, refs=REFS).check(batch(DAY, n=1000, seed=622).drop(columns=["net", "tax", "shipping", "total"]),
                                              DAY, REFS)
    assert v.block and v.drift_metric == "rows" and v.drift_z == pytest.approx(50.0), str(v)     # no amount to lean on
    assert not g.check(batch(DAY, n=1990, seed=624), DAY, REFS).block
    assert not g.check(batch(DAY, n=2600, seed=625), DAY, REFS).block         # more rows: a note, not drift
    steady = Gate.fit([(d, batch(d, n=2000 + i % 3, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))],
                      refs=REFS)                                               # a spread of one row: under 1% as well
    assert steady.to_dict()["drift"]["sd"]["rows"] == pytest.approx(0.01 * steady.drift.mu["rows"])
    assert not steady.check(batch(DAY, n=1990, seed=626), DAY, REFS).block


def test_limits_are_wider_for_a_short_history(tmp_path):
    """With 5 past batches a z of 3 says little. From 30 batches on nothing is widened."""
    assert [D.widen(n) for n in (5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 29, 30, 365)] == \
           [2.17, 1.78, 1.57, 1.44, 1.35, 1.29, 1.2, 1.13, 1.06, 1.02, 1.0, 1.0, 1.0]
    assert all(D.widen(n) >= D.widen(n + 1) for n in range(5, 40))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        g = Gate.fit(varied(6), refs=REFS)
    assert g.to_dict()["drift"]["batches"] == 6 and g.drift.batches == 6
    b = batch(DAY, n=1700, seed=630)
    z6 = g.check(b, DAY, REFS).drift_z
    parts6 = g.check(b, DAY, REFS).drift_parts
    g.save(tmp_path / "six.json")
    assert Gate.load(tmp_path / "six.json").check(b, DAY, REFS).drift_z == pytest.approx(z6)
    g.drift.batches = 30
    v30 = g.check(b, DAY, REFS)
    assert z6 > 1 and z6 == pytest.approx(v30.drift_z / 1.78)
    assert parts6["base"] == pytest.approx(v30.drift_parts["base"] / 1.78)


def test_fit_still_warns_when_history_is_short():
    with pytest.warns(UserWarning, match="only 6 past batches"):
        Gate.fit(varied(6), refs=REFS)


# ================================================================ row hashes for the last 90 past batches

def test_row_hashes_are_kept_for_the_last_90_past_batches_only():
    """A year of history made a rules file of 5.9 MB. A batch from further back, sent again, is still caught when
    it is given as previous=."""
    assert A.KEEP == 90
    days = pd.date_range("2023-09-01", periods=100)
    h = [(d, batch(d, n=200, seed=i)) for i, d in enumerate(days)]
    g = Gate.fit(h, refs=REFS)
    st = g.added["resend_hash"]
    assert len(st["samples"]) == 90 and st["first"] == 10
    day = pd.Timestamp("2023-12-20")

    def sent_again(i):
        old = h[i][1].copy()
        old["invoice_time"] = day + (old["invoice_time"] - old["invoice_time"].dt.normalize())
        return old

    for i, want in ((99, "past batch 100"), (10, "past batch 11")):
        v = g.check(sent_again(i), day, REFS)
        said = [b.rule for b in v.breaks if b.source == "resend_hash"]
        assert v.block and len(said) == 1 and said[0].endswith("%s (dates left out)" % want), (i, str(v))
    v = g.check(sent_again(9), day, REFS)                         # the newest batch whose hashes were let go
    assert not [b for b in v.breaks if b.source == "resend_hash"], str(v)
    assert g.check(sent_again(9), day, REFS, previous=h[9][1]).block


def test_a_shorter_history_keeps_every_past_batch(gate):
    st = gate.added["resend_hash"]
    assert len(st["samples"]) == 30 and st.get("first", 0) == 0


# ================================================================ the rules files of earlier versions

COMPAT_REFS = {"stores": set(range(100, 130))}
COMPAT_DAY = "2024-01-20"
VERSIONS = ["0.3.1", "0.4.0", "0.5.0", "0.5.0-add"]
STORED = VERSIONS + ["0.6.0", "0.6.0-add"]                # the last two since 0.7.0: files of format 5


def exact_floats():
    """How to read the stored numbers digit for digit: pandas 3.1 does it unasked, and warns when asked."""
    return {} if tuple(int(x) for x in pd.__version__.split(".")[:2]) >= (3, 1) else {"float_precision": "round_trip"}


def compat_cases():
    df = pd.read_csv(COMPAT / "cases.csv", **exact_floats())
    return {k: g.drop(columns="case").reset_index(drop=True) for k, g in df.groupby("case", sort=False)}


def ask(g, name, cs):
    """One case, asked as tests/data/compat/make.py asked the version that wrote the file."""
    if name == "lost_column":
        return g.check(cs["good"].drop(columns=["tax"]), COMPAT_DAY, COMPAT_REFS)
    if name == "no_day":
        return g.check(cs["good"], None, COMPAT_REFS)
    if name == "again":
        return g.check(cs["again"], "2024-01-21", COMPAT_REFS, previous=cs["good"])
    return g.check(cs[name], COMPAT_DAY, COMPAT_REFS)


def same_verdict(v, w, name):
    firm = sorted((b.rule, b.level, b.source) for b in v.breaks if b.level != "note")
    assert v.block == w["block"], (name, str(v))
    assert v.reasons == w["reasons"], (name, str(v))
    assert firm == sorted((b["rule"], b["level"], b["source"]) for b in w["breaks"] if b["level"] != "note"), (name, str(v))
    for b in w["breaks"]:
        mine = [x for x in v.breaks if x.rule == b["rule"] and x.level == b["level"]]
        assert len(mine) == 1, (name, b["rule"], str(v))          # also every note that version gave
        assert mine[0].rate == pytest.approx(b["rate"]) and mine[0].tolerance == pytest.approx(b["tolerance"])
    old = [(b["rule"], b["level"]) for b in w["breaks"]]
    assert [(b.rule, b.level) for b in v.breaks if (b.rule, b.level) in old] == old, (name, str(v))    # and their order
    assert v.drift_metric == w["drift_metric"] and v.drift_z == pytest.approx(w["drift_z"], rel=1e-6), (name, str(v))


@pytest.mark.parametrize("version", STORED)
def test_a_rules_file_of_an_earlier_version_gives_the_verdicts_that_version_gave(version):
    """The files were written by the released code of each version (tests/data/compat/make.py). The same pass or
    block, the same reasons, the same clear and slight breaks, the same drift. Notes may be added, never taken away."""
    g = Gate.load(COMPAT / ("rules-%s.json" % version))
    want = json.loads((COMPAT / ("verdicts-%s.json" % version)).read_text(encoding="utf-8"))
    cs = compat_cases()
    assert sorted(want) == sorted(list(cs) + ["lost_column", "no_day"])
    assert sum(w["block"] for w in want.values()) >= 5 and not want["good"]["block"]      # the cases do tell apart
    for name, w in want.items():
        same_verdict(ask(g, name, cs), w, name)


@pytest.mark.parametrize("version", VERSIONS)
def test_saving_an_earlier_rules_file_again_keeps_its_format_and_its_judgment(version, tmp_path):
    """`batchgate drop` loads a file and saves it: an older file must stay the file older versions can read."""
    src = COMPAT / ("rules-%s.json" % version)
    was = json.loads(src.read_text(encoding="utf-8"))
    g = Gate.load(src)
    gone = g.drop(len(g.rules))
    g.save(tmp_path / "again.json")
    now = json.loads((tmp_path / "again.json").read_text(encoding="utf-8"))
    assert now["format"] == was["format"] and "form" not in now["drift"] and "fitted" not in now
    assert len(gone) == 1 and now["rules"] == was["rules"][:-1] and now["drift"] == was["drift"]
    assert now.get("added") == was.get("added")
    want = json.loads((COMPAT / ("verdicts-%s.json" % version)).read_text(encoding="utf-8"))
    same_verdict(ask(Gate.load(tmp_path / "again.json"), "unit", compat_cases()), want["unit"], "unit")


def test_an_earlier_rules_file_keeps_the_drift_log_it_was_written_with():
    """The changes to the drift log come with a new fit. A file from 0.5.0 judges as 0.5.0 did."""
    spec = importlib.util.spec_from_file_location("compat_make", COMPAT / "make.py")
    make = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make)
    g = Gate.load(COMPAT / "rules-0.5.0.json")
    assert "total.distinct" in g.drift.mu.index
    big = pd.concat([make.lines(COMPAT_DAY, seed=60 + i) for i in range(3)], ignore_index=True)     # 900 clean rows
    v = g.check(big, COMPAT_DAY, COMPAT_REFS)
    assert v.block and v.drift_metric.endswith(".distinct") and not [b for b in v.breaks if "more rows" in b.rule], str(v)
    fresh = Gate.fit(make.history(), refs=COMPAT_REFS)
    assert not fresh.check(big, COMPAT_DAY, COMPAT_REFS).block


def test_format_5_and_what_earlier_versions_will_say(gate, tmp_path):
    assert G.FORMAT == 5 and gate.to_dict()["format"] == 5
    d = gate.to_dict()
    d["format"] = 6
    (tmp_path / "later.json").write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ValueError, match="newer batchgate"):
        Gate.load(tmp_path / "later.json")


# ================================================================ sums per group (no test until 0.6.0)

def senders(day, seed, n=1500):
    """Three senders write the same total three ways: A with shipping, B with shipping and a fee, C without either."""
    rng = np.random.default_rng(seed)
    sender = rng.choice(["A", "B", "C"], n, p=[0.5, 0.3, 0.2])
    net = rng.gamma(2.0, 40.0, n).round(2)
    tax = (net * 0.17).round(2)
    ship = rng.choice([4.99, 9.99, 14.99], n)
    fee = rng.choice([1.0, 2.5, 4.0], n)
    total = np.where(sender == "C", net + tax, np.where(sender == "B", net + tax + ship + fee, net + tax + ship)).round(2)
    return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                         "id": np.arange(n) + seed * 100000, "sender": sender, "tiny": rng.choice(["x", "y"], n, p=[0.99, 0.01]),
                         "net": net, "tax": tax, "shipping": ship, "fee": fee, "total": total})


@pytest.fixture(scope="module")
def by_sender():
    return Gate.fit([(d, senders(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=20))])


def test_a_sum_that_differs_by_group_is_learned_for_each_group(by_sender):
    assert texts(by_sender, "sum") == ["total = net + tax + shipping when sender=A",
                                       "total = net + tax + shipping + fee when sender=B",
                                       "total = net + tax when sender=C"]
    for i in range(5):
        v = by_sender.check(senders(DAY, 640 + i), DAY)
        assert not v.block and not [b for b in v.breaks if b.level != "note"], str(v)


def test_a_sum_broken_in_one_group_names_that_group(by_sender):
    d = senders(DAY, 650)
    m = (d["sender"] == "C").to_numpy() & (np.arange(len(d)) % 2 == 0)
    d.loc[m, "total"] = (d.loc[m, "total"] + d.loc[m, "shipping"]).round(2)        # C starts to write it as A does
    v = by_sender.check(d, DAY)
    b = one(v, "total = net + tax when sender=C")
    assert v.block and named(v, "clear") == ["total = net + tax when sender=C"], str(v)
    assert b.rows == int(m.sum()) and b.rate == pytest.approx(m.sum() / (d["sender"] == "C").sum())
    rows = by_sender.bad_rows(d, DAY)
    assert rows["batchgate_row"].tolist() == (np.flatnonzero(m) + 1).tolist() and (rows["sender"] == "C").all()


def test_one_sum_everywhere_is_not_split_into_groups(gate):
    assert texts(gate, "sum") == [SUM]


# ================================================================ row_count (experimental)

MON, SUN = "2024-03-04", "2024-03-03"
SET_KEYS = {"n", "median", "min", "max", "stretch"}


def week_hist(weeks=8, days=True, weekend=True):
    """Eight weeks from Monday 1 January 2024: about 2,000 rows on a weekday, about 600 on a Saturday or Sunday."""
    rng = np.random.default_rng(11)
    out = []
    for i, d in enumerate(pd.date_range("2024-01-01", periods=7 * weeks)):
        n = int(rng.integers(560, 641)) if d.weekday() >= 5 else int(rng.integers(1900, 2101))
        if weekend or d.weekday() < 5:
            out.append((d if days else None, batch(d, n=n, seed=i)))
    return out


def band(counts):
    """The middle count, and how far a batch may be from it: half as far again at least, and a quarter beyond the
    furthest any past batch was from the middle of the others."""
    c = np.array(counts, dtype=float)
    furthest = max(max(np.median(np.delete(c, i)) / c[i], c[i] / np.median(np.delete(c, i))) for i in range(len(c)))
    return float(np.median(c)), max(1.5, 1.25 * furthest)


def counts_of(hist, weekday=None):
    return [len(df) for d, df in hist if weekday is None or d.weekday() == weekday]


def rc(v, level=None):
    return [b for b in v.breaks if b.source == "row_count" and (level is None or b.level == level)]


@pytest.fixture(scope="module")
def counted():
    return Gate.fit(week_hist(), refs=REFS, add=["row_count"])


def test_row_count_is_experimental_and_off_unless_asked_for(gate, counted):
    assert "row_count" in A.NAMES and "row_count" in A.EXPERIMENTAL and "row_count" not in A.DEFAULT
    assert "row_count" not in gate.added
    st = counted.added["row_count"]
    assert set(st) == {"all", "weekday"} and set(st["all"]) == SET_KEYS
    assert sorted(st["weekday"]) == [str(i) for i in range(7)] and all(set(s) == SET_KEYS for s in st["weekday"].values())
    med, stretch = band(counts_of(week_hist(), 0))
    mon = st["weekday"]["0"]
    assert mon["n"] == 8 and mon["median"] == med and mon["stretch"] == pytest.approx(stretch) and stretch == 1.5
    assert mon["min"] == min(counts_of(week_hist(), 0)) and mon["max"] == max(counts_of(week_hist(), 0))
    assert st["all"]["n"] == 56 and st["all"]["stretch"] == pytest.approx(band(counts_of(week_hist()))[1]) and st["all"]["stretch"] > 3
    assert json.loads(json.dumps(counted.to_dict()))["added"]["row_count"] == counted.to_dict()["added"]["row_count"]


def test_a_monday_with_a_sundays_rows_is_blocked_by_row_count_and_by_nothing_else(counted):
    """Over all days 600 rows is ordinary (every weekend has them), so the drift log passes it."""
    thin = batch(MON, n=600, seed=700)
    assert not Gate.fit(week_hist(), refs=REFS).check(thin, MON, REFS).block
    v = counted.check(thin, MON, REFS)
    b = rc(v)[0]
    med, stretch = band(counts_of(week_hist(), 0))
    assert v.block and v.reasons == ["1 rule(s) clearly broken"] and len(rc(v)) == 1, str(v)
    assert b.level == "clear" and "600" in b.rule and "far fewer" in b.rule and "Monday" in b.rule
    assert b.rate == pytest.approx(600 / med) and b.tolerance == pytest.approx(1 / stretch) and b.floor is True and b.rows is None
    line = [ln for ln in str(v).splitlines() if "far fewer" in ln][0]
    assert "[row_count]" in line and "% of rows" not in line


def test_row_count_uses_no_call_that_pandas_warns_about():
    """pandas 3.1 warns on `Timestamp.dayofweek`; a check must not print a warning from our own lines."""
    ours = str(Path(batchgate.__file__).parent)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        g = Gate.fit(week_hist(), add=["row_count"])
        g.check(batch(MON, n=600, seed=713), MON, REFS)
        g.audit(week_hist(weeks=2))
    assert [str(w.message) for w in seen if str(w.filename).startswith(ours)] == []


def test_each_weekday_is_judged_against_its_own_past(counted):
    assert not rc(counted.check(batch(SUN, n=600, seed=701), SUN, REFS))
    assert not rc(counted.check(batch(MON, n=2000, seed=702), MON, REFS))
    v = counted.check(batch(SUN, n=2000, seed=703), SUN, REFS)
    b = rc(v, "clear")[0]
    med, stretch = band(counts_of(week_hist(), 6))
    assert v.block and "far more" in b.rule and "Sunday" in b.rule and "2,000" in b.rule
    assert b.rate == pytest.approx(2000 / med) and b.tolerance == pytest.approx(stretch) and b.floor is False


def test_a_count_outside_what_history_saw_but_not_far_is_a_note(counted):
    lo, hi = min(counts_of(week_hist(), 0)), max(counts_of(week_hist(), 0))
    v = counted.check(batch(MON, n=lo - 150, seed=704), MON, REFS)
    assert len(rc(v)) == 1 and rc(v)[0].level == "note" and "fewer rows than any past Monday" in rc(v)[0].rule
    assert not any("row" in r for r in v.reasons)
    v = counted.check(batch(MON, n=hi + 150, seed=705), MON, REFS)
    assert len(rc(v)) == 1 and rc(v)[0].level == "note" and "more rows than any past Monday" in rc(v)[0].rule and not v.block
    assert not [b for b in notes(v, "batch") if "more rows" in b.rule]         # said once, by row_count


def test_without_a_day_a_batch_is_judged_against_all_days(counted):
    assert not rc(counted.check(batch(MON, n=600, seed=706), None, REFS))
    v = counted.check(batch(MON, n=200, seed=707), None, REFS)
    assert rc(v, "clear") and "Monday" not in rc(v)[0].rule and "far fewer" in rc(v)[0].rule


def test_a_weekday_with_too_little_past_is_judged_against_all_days():
    """Fewer than 4 past batches of a weekday say too little about it; a weekday never seen says nothing."""
    assert A.MIN_WEEKDAY == 4
    three = Gate.fit(week_hist(weeks=3), refs=REFS, add=["row_count"])
    assert three.added["row_count"]["weekday"] == {}
    assert not rc(three.check(batch(MON, n=600, seed=708), MON, REFS))
    no_weekend = Gate.fit(week_hist(weekend=False), refs=REFS, add=["row_count"])
    assert sorted(no_weekend.added["row_count"]["weekday"]) == ["0", "1", "2", "3", "4"]
    v = no_weekend.check(batch(SUN, n=600, seed=709), SUN, REFS)
    assert rc(v, "clear") and "Sunday" not in rc(v)[0].rule
    no_days = Gate.fit(week_hist(days=False), refs=REFS, add=["row_count"])
    assert no_days.added["row_count"]["weekday"] == {} and not rc(no_days.check(batch(MON, n=600, seed=710), MON, REFS))


def test_row_count_is_kept_in_the_rules_file(counted, tmp_path, capsys):
    counted.save(tmp_path / "r.json")
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["format"] == 5
    again = Gate.load(tmp_path / "r.json")
    thin = batch(MON, n=600, seed=711)
    assert str(again.check(thin, MON, REFS)) == str(counted.check(thin, MON, REFS)) and again.check(thin, MON, REFS).block
    assert run(["info", str(tmp_path / "r.json")]) == 0
    assert "row_count" in capsys.readouterr().out
    assert counted.check(thin.iloc[:0], MON, REFS).reasons == ["the batch is empty"]


def test_cli_add_row_count(files, tmp_path, capsys):
    rules = str(tmp_path / "rules.json")
    assert run(["fit", files["hist"], "--split-by", "invoice_time", "-o", rules, "--ref", files["ref"], "--add", "row_count"]) == 0
    capsys.readouterr()
    files["frames"]["good"].iloc[:100].to_csv(tmp_path / "thin.csv", index=False)
    assert run(["check", str(tmp_path / "thin.csv"), "-r", rules, "--ref", files["ref"], "--day", "2024-02-01"]) == 1
    assert "far fewer" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["fit", "--help"])
    assert "row_count" in capsys.readouterr().out


# ================================================================ audit (experimental)

def taxed(day, seed, share=0.0, n=2000, price=1.0):
    """After a change of law a share of the exempt customers pay tax. price: every amount times this."""
    d = batch(day, n=n, seed=seed, scale=price)
    m = (d["exempt"] == 1).to_numpy() & (np.random.default_rng(seed + 50).random(len(d)) < share)
    d.loc[m, "tax"] = (d.loc[m, "net"] * 0.17).round(2)
    d.loc[m, "total"] = (d.loc[m, "net"] + d.loc[m, "tax"] + d.loc[m, "shipping"]).round(2)
    return d


def newer(share=0.0, price=1.0, days=True):
    return [(d if days else None, taxed(d, 800 + i, share, price=price))
            for i, d in enumerate(pd.date_range("2024-02-01", periods=10))]


def test_audit_counts_for_every_rule_the_newer_batches_that_broke_it(gate):
    before = json.dumps(gate.to_dict())
    a = gate.audit(newer(share=0.4), refs=REFS)
    assert set(a) == {"batches", "rules", "drift"} and a["batches"] == 10
    assert [r["number"] for r in a["rules"]] == list(range(1, len(gate.rules) + 1))
    assert [r["rule"] for r in a["rules"]] == texts(gate)
    assert all(set(r) == {"number", "rule", "batches", "broken", "clear", "noted", "worst", "hist_max"} for r in a["rules"])
    row = [r for r in a["rules"] if r["rule"] == "tax = 0 when exempt = 1"][0]
    assert row["batches"] == 10 and row["broken"] == 10 and row["clear"] == 10 and row["hist_max"] == 0.0
    assert 0.25 < row["worst"] < 0.55
    assert row["noted"] == 0
    assert all(r["broken"] == 0 and r["clear"] == 0 and r["noted"] == 0 and r["worst"] == 0.0 for r in a["rules"] if r is not row)
    assert json.dumps(gate.to_dict()) == before                   # audit reads: the rules stay as they are
    assert json.loads(json.dumps(a)) == a


def test_audit_of_clean_newer_batches_finds_nothing(gate):
    a = gate.audit(newer(), refs=REFS)
    assert all(r["broken"] == 0 for r in a["rules"]) and a["drift"]["extreme"] == 0
    assert set(a["drift"]) == {"unusual", "extreme", "metrics"} and a["drift"]["metrics"] == {}


def test_audit_counts_extreme_drift_and_names_its_metrics(gate):
    a = gate.audit(newer(price=3.0), refs=REFS)                  # prices tripled: every sum still holds
    assert a["drift"]["extreme"] == 10 and a["drift"]["unusual"] == 10
    assert sum(a["drift"]["metrics"].values()) == 10 and all(m.split(".")[0] in ("net", "tax", "total") for m in a["drift"]["metrics"])
    assert all(r["broken"] == 0 for r in a["rules"] if r["rule"] == SUM)


def test_audit_counts_a_missing_column_as_broken_and_a_few_rows_as_not(gate):
    lost = newer()
    lost[3] = (lost[3][0], lost[3][1].drop(columns=["tax"]))
    row = [r for r in gate.audit(lost, refs=REFS)["rules"] if r["rule"] == SUM][0]
    assert (row["batches"], row["broken"], row["clear"], row["worst"]) == (10, 1, 1, 1.0)
    few = newer()
    few[2][1].loc[few[2][1].index[:3], "total"] += 1.0            # 0.15% of one batch: a note in `check`
    row = [r for r in gate.audit(few, refs=REFS)["rules"] if r["rule"] == SUM][0]
    assert (row["broken"], row["clear"], row["noted"]) == (0, 0, 1) and row["worst"] == pytest.approx(3 / 2000)


def test_audit_counts_a_rule_that_is_a_note_by_its_kind_as_noted_never_as_broken():
    g = Gate.fit(sales_hist(), add=["non_negative"], drift_block=None)
    later = []
    for i, d in enumerate(pd.date_range("2024-02-01", periods=6)):
        df = sales(d, seed=350 + i)
        if i < 4:                                                 # a twentieth of the sales with a flipped sign
            sale = df.index[df["kind"] == "sale"]
            hit = sale[:len(sale) // 20]
            df.loc[hit, "amount"] = -df.loc[hit, "amount"]
        later.append((d, df))
    row = [r for r in g.audit(later)["rules"] if r["rule"] == "amount never negative when kind=sale"][0]
    assert (row["broken"], row["clear"], row["noted"]) == (0, 0, 4) and 0.03 < row["worst"] < 0.07


def test_cli_audit_does_not_call_a_rule_never_over_its_history_when_it_was(tmp_path, capsys):
    """A never-negative rule inside a group says nothing under the slight limit, so `audit` does not list it; it must
    not be counted among the rules that were never over their history either."""
    g = Gate.fit(sales_hist(), add=["non_negative"], drift_block=None)
    g.save(tmp_path / "r.json")
    later = []
    for i, d in enumerate(pd.date_range("2024-02-01", periods=5)):
        df = sales(d, seed=360 + i)
        sale = df.index[df["kind"] == "sale"]
        df.loc[sale[:1], "amount"] = -df.loc[sale[:1], "amount"]              # one sale with a flipped sign
        if i == 0:
            df = pd.concat([df, df.iloc[:200]], ignore_index=True)            # and 200 rows sent twice: a rule to list
        df.to_csv(tmp_path / ("d%d.csv" % i), index=False)
        later.append((d, df))
    a = g.audit(later)
    row = [r for r in a["rules"] if r["rule"] == "amount never negative when kind=sale"][0]
    assert (row["broken"], row["noted"]) == (0, 0) and 0 < row["worst"] < 0.002
    plain = g.audit([df for _, df in later])                     # as the command reads separate files: without a day
    still = sum(r["batches"] > 0 and r["worst"] <= r["hist_max"] for r in plain["rules"])
    assert still == len(g.rules) - 4                              # two listed, one not checked, and this one
    assert run(["audit", str(tmp_path / "r.json")] + [str(tmp_path / ("d%d.csv" % i)) for i in range(5)]) == 0
    out = capsys.readouterr().out
    said = re.search(r"(\d+) rules? w(?:as|ere) never over (?:its|their) history", out)
    assert said and int(said.group(1)) == still, out


def test_audit_without_days_leaves_the_day_rules_unchecked(gate):
    a = gate.audit([df for _, df in newer(share=0.4)], refs=REFS)
    day_rule = [r for r in a["rules"] if r["rule"] == "date(invoice_time) = batch day"][0]
    assert day_rule["batches"] == 0 and day_rule["broken"] == 0
    assert [r for r in a["rules"] if r["rule"] == "tax = 0 when exempt = 1"][0]["broken"] == 10
    with pytest.raises(ValueError, match="list of DataFrames"):
        gate.audit(newer()[0][1], refs=REFS)
    with pytest.raises(ValueError, match="reference tables"):
        gate.audit(newer())


def test_cli_audit_lists_the_rules_that_broke_and_how_to_drop_them(files, tmp_path, capsys):
    later = pd.concat([taxed(d, 820 + i, 0.4, n=500) for i, d in enumerate(pd.date_range("2024-02-01", periods=10))])
    later.to_csv(tmp_path / "later.csv", index=False)
    g = Gate.load(files["rules"])
    number = texts(g).index("tax = 0 when exempt = 1") + 1
    assert run(["audit", files["rules"], str(tmp_path / "later.csv"), "--split-by", "invoice_time", "--ref", files["ref"]]) == 0
    out = capsys.readouterr().out
    line = [ln for ln in out.splitlines() if "tax = 0 when exempt = 1" in ln]
    assert len(line) == 1 and re.match(r"\s*%d\s" % number, line[0]) and "broken in 10 of 10 batches" in line[0], out
    assert "channel in its 3 known values" not in out             # a rule that never broke is not listed
    assert "batchgate drop" in out and ("%d rules were never over their history" % (len(g.rules) - 1)) in out
    assert json.loads(Path(files["rules"]).read_text(encoding="utf-8")) == g.to_dict()       # the file is not touched


def test_cli_audit_lists_a_rule_that_was_only_ever_a_little_over_its_history(files, tmp_path, capsys):
    """The rule behind a small note that comes back day after day: `check` never blocks on it, `audit` names it."""
    parts = [batch(d, n=1000, seed=880 + i) for i, d in enumerate(pd.date_range("2024-02-01", periods=10))]
    for df in parts[:7]:
        df.loc[5, "total"] += 1.0                                 # one row in 1,000 on seven of the ten days
    pd.concat(parts).to_csv(tmp_path / "later.csv", index=False)
    g = Gate.load(files["rules"])
    assert run(["audit", files["rules"], str(tmp_path / "later.csv"), "--split-by", "invoice_time", "--ref", files["ref"]]) == 0
    out = capsys.readouterr().out
    line = [ln for ln in out.splitlines() if SUM in ln]
    assert len(line) == 1 and re.match(r"\s*%d\s" % (texts(g).index(SUM) + 1), line[0]), out
    assert "a little over its history in 7 of 10 batches" in line[0] and "worst 0.10% of rows" in line[0], out
    assert "broken" not in line[0] and "no rule broke" not in out
    assert ("%d rules were never over their history" % (len(g.rules) - 1)) in out and "batchgate drop" in out
    parts[8].loc[:299, "tax"] = 0.0                               # and on one more day it is clearly broken
    pd.concat(parts).to_csv(tmp_path / "later.csv", index=False)
    assert run(["audit", files["rules"], str(tmp_path / "later.csv"), "--split-by", "invoice_time", "--ref", files["ref"]]) == 0
    line = [ln for ln in capsys.readouterr().out.splitlines() if SUM in ln]
    assert len(line) == 1 and "broken in 1 of 10 batches (clear in 1), a little over in 7 more, worst " in line[0], line


def test_cli_audit_of_clean_batches_and_of_a_missing_file(files, tmp_path, capsys):
    later = pd.concat([batch(d, n=500, seed=840 + i) for i, d in enumerate(pd.date_range("2024-02-01", periods=6))])
    later.to_csv(tmp_path / "later.csv", index=False)
    assert run(["audit", files["rules"], str(tmp_path / "later.csv"), "--split-by", "invoice_time", "--ref", files["ref"]]) == 0
    out = capsys.readouterr().out
    assert "no rule broke" in out and "6 batches" in out
    assert run(["audit", files["rules"], str(tmp_path / "nothing.csv"), "--ref", files["ref"]]) == 2
    assert "may be a bug" not in capsys.readouterr().err


# ================================================================ min_hold (experimental)

def metered(day, seed, n=1500, off=0.15):
    """A total that is the sum of three sources on most rows; on the others a fourth source, not in the table."""
    rng = np.random.default_rng(seed)
    coal, gas, wind = (rng.gamma(2.0, 30.0, n).round(2) for _ in range(3))
    other = np.where(rng.random(n) < off, rng.gamma(2.0, 10.0, n).round(2) + 0.5, 0.0)
    late = np.where(rng.random(n) < (0.05 if seed == 12 else 0.004), np.nan, 1.5)
    return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                         "id": np.arange(n) + seed * 100000, "coal": coal, "gas": gas, "wind": wind,
                         "total": (coal + gas + wind + other).round(2), "late": late + rng.random(n).round(3)})


def meter_hist():
    return [(d, metered(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]


METER_SUM = "total = coal + gas + wind"


def test_a_rule_that_held_on_less_than_98_percent_is_kept_when_asked_for():
    plain = Gate.fit(meter_hist())
    assert METER_SUM not in texts(plain) and "late never empty" not in texts(plain)
    assert "min_hold" not in plain.fitted
    g = Gate.fit(meter_hist(), min_hold=0.8)
    rule = [r for r in g.rules if R.describe(r) == METER_SUM][0]
    assert 0.1 < rule["hist_max"] <= 0.2 and g.fitted["min_hold"] == 0.8
    assert set(texts(plain)) <= set(texts(g))                     # nothing is lost
    for i in range(5):
        v = g.check(metered(DAY, 860 + i), DAY)
        assert not v.block and not [b for b in v.breaks if b.rule == METER_SUM and b.level != "note"], str(v)
    v = g.check(metered(DAY, 870, off=0.7), DAY)
    assert v.block and one(v, METER_SUM).level == "clear" and one(v, METER_SUM).tolerance == rule["hist_max"]


def split(day, seed, n=1000, k=200):
    """On exactly k rows of every batch the end comes before the start, and amount is not qty x price."""
    rng = np.random.default_rng(seed)
    start = pd.Series(pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 40000, n), unit="s"))
    end = start + pd.to_timedelta(rng.integers(60, 3600, n), unit="s")
    late = rng.choice(n, k, replace=False)
    end.iloc[late] = start.iloc[late] - pd.Timedelta(seconds=30)
    qty, price = rng.integers(1, 12, n), rng.gamma(2.0, 12.0, n).round(2) + 0.5
    amount = (qty * price).round(2)
    off = rng.choice(n, int(k * 0.75), replace=False)
    amount[off] = (amount[off] * 0.9).round(2)
    return pd.DataFrame({"start": start, "end": end, "id": np.arange(n) + seed * 100000, "qty": qty, "price": price,
                         "amount": amount})


def test_min_hold_counts_a_rule_that_held_on_exactly_that_share_and_reaches_the_product_search():
    h = [(d, split(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    plain = Gate.fit(h, add=["product"])
    assert "start <= end" not in texts(plain) and not texts(plain, "product")
    g = Gate.fit(h, add=["product"], min_hold=0.8)
    assert [r["hist_max"] for r in g.rules if R.describe(r) == "start <= end"] == [0.2]      # 80% exactly: kept
    assert texts(g, "product") == ["amount = qty x price"]
    assert "start <= end" not in texts(Gate.fit(h, min_hold=0.81))


def test_min_hold_keeps_a_never_empty_rule_that_one_past_batch_broke_more():
    """`late` is empty on 5% of one past batch: the usual 98% drops its rule, 90% keeps it with that 5% as its limit."""
    g = Gate.fit(meter_hist(), min_hold=0.9)
    rule = [r for r in g.rules if R.describe(r) == "late never empty"][0]
    assert 0.03 < rule["hist_max"] < 0.08 and METER_SUM not in texts(g)       # the sum held on about 85% only
    assert texts(Gate.fit(meter_hist(), min_hold=0.98)) == texts(Gate.fit(meter_hist()))


@pytest.mark.parametrize("bad", [0.3, 0.49, 1.01, 2, -1])
def test_min_hold_outside_its_range_is_refused(bad):
    with pytest.raises(ValueError, match="min_hold"):
        Gate.fit(meter_hist(), min_hold=bad)


def test_cli_min_hold(tmp_path, capsys):
    pd.concat([df for _, df in meter_hist()]).to_csv(tmp_path / "h.csv", index=False)
    rules = str(tmp_path / "rules.json")
    assert run(["fit", str(tmp_path / "h.csv"), "--split-by", "at", "-o", rules, "--min-hold", "0.8"]) == 0
    capsys.readouterr()
    assert run(["show", rules]) == 0
    assert METER_SUM in capsys.readouterr().out
    assert run(["fit", str(tmp_path / "h.csv"), "--split-by", "at", "-o", rules, "--min-hold", "2"]) == 2
    err = capsys.readouterr().err
    assert "min_hold" in err and "may be a bug" not in err
    with pytest.raises(SystemExit):
        main(["fit", "--help"])
    assert "--min-hold" in capsys.readouterr().out


# ================================================================ not_after_day (experimental)

def events(day, seed, n=1500, ahead=0.0):
    """A feed with late rows: an event is from the batch's day or up to three days before it."""
    rng = np.random.default_rng(seed)
    back = rng.choice([0, 1, 2, 3], n, p=[0.7, 0.15, 0.1, 0.05])
    d = pd.DataFrame({
        "event_time": pd.Timestamp(day) - pd.to_timedelta(back, unit="D") + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
        "loaded_at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 3600, n), unit="s"),
        "id": np.arange(n) + seed * 100000, "kind": rng.choice(["a", "b", "c"], n),
        "amount": rng.gamma(2.0, 20.0, n).round(2)})
    if ahead:
        m = rng.random(n) < ahead
        d.loc[m, "event_time"] += pd.Timedelta(days=400)
    return d


def event_hist(days=True):
    return [(d if days else None, events(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]


NOT_AFTER = "date(event_time) <= batch day"


def test_no_dates_after_the_batch_day_is_learned_when_asked_for():
    assert R.EXPERIMENTAL == ("product", "non_negative", "not_after_day") and "not_after_day" not in R.KINDS
    plain = Gate.fit(event_hist())
    g = Gate.fit(event_hist(), add=["not_after_day"])
    assert "date(loaded_at) = batch day" in texts(plain) and not texts(plain, "not_after_day")
    assert texts(g, "not_after_day") == [NOT_AFTER]               # loaded_at has the stronger rule already
    assert texts(g)[:-1] == texts(plain)
    rule = [r for r in g.rules if r["type"] == "not_after_day"][0]
    assert rule["a"] == "event_time" and rule["hist_max"] == 0.0
    for i in range(5):
        assert not g.check(events(DAY, 880 + i), DAY).breaks


def test_dates_after_the_batch_day_block_only_with_the_rule(tmp_path):
    plain = Gate.fit(event_hist())
    g = Gate.fit(event_hist(), add=["not_after_day"])
    bad = events(DAY, 890, ahead=0.05)
    hit = int((bad["event_time"] > pd.Timestamp(DAY) + pd.Timedelta(days=1)).sum())
    assert not plain.check(bad, DAY).block                        # dates 400 days ahead passed until now
    v = g.check(bad, DAY)
    b = one(v, NOT_AFTER)
    assert v.block and b.level == "clear" and b.rows == hit and b.rate == pytest.approx(hit / len(bad))
    assert g.bad_rows(bad, DAY)["batchgate_rules"].tolist() == [NOT_AFTER] * hit
    assert not g.check(bad, None).block and not g.check(bad, None).breaks       # no day given: nothing to compare with
    text_dates = bad.assign(event_time=bad["event_time"].astype(str))
    assert one(g.check(text_dates, DAY), NOT_AFTER).rows == hit                 # as a CSV file gives them
    g.save(tmp_path / "r.json")
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["format"] == 5
    assert str(Gate.load(tmp_path / "r.json").check(bad, DAY)) == str(v)
    lost = g.check(bad.drop(columns=["event_time"]), DAY)
    assert lost.block and NOT_AFTER + " (column missing)" in named(lost, "clear")


def test_not_after_day_needs_days_in_history():
    g = Gate.fit(event_hist(days=False), add=["not_after_day"])
    assert not texts(g, "not_after_day")


def test_a_late_row_one_day_ahead_counts_and_the_same_day_does_not():
    g = Gate.fit(event_hist(), add=["not_after_day"])
    d = events(DAY, 891)
    d.loc[0, "event_time"] = pd.Timestamp(DAY) + pd.Timedelta(hours=23, minutes=59)      # the batch's own day
    assert not g.check(d, DAY).breaks
    d.loc[0, "event_time"] = pd.Timestamp(DAY) + pd.Timedelta(days=1)                    # midnight of the next
    assert one(g.check(d, DAY), NOT_AFTER).rows == 1


def test_cli_add_not_after_day_and_the_names_it_lists(tmp_path, capsys):
    pd.concat([df for _, df in event_hist()]).to_csv(tmp_path / "h.csv", index=False)
    rules = str(tmp_path / "rules.json")
    assert run(["fit", str(tmp_path / "h.csv"), "--split-by", "loaded_at", "-o", rules, "--add", "not_after_day"]) == 0
    capsys.readouterr()
    assert run(["show", rules]) == 0
    assert NOT_AFTER in capsys.readouterr().out
    assert run(["fit", str(tmp_path / "h.csv"), "--split-by", "loaded_at", "-o", rules, "--add", "no_such_thing"]) == 2
    err = capsys.readouterr().err
    for name in ("presence", "unit_signature", "row_count", "product", "non_negative", "not_after_day"):
        assert name in err, err


# ================================================================ the version and the words

def test_version_and_words_of_0_6_0():
    assert tuple(int(x) for x in batchgate.__version__.split(".")[:2]) >= (0, 6)
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## 0.6.0" in log and log.index("## 0.6.0") < log.index("## 0.5.0")
    entry = log.split("## 0.6.0", 1)[1].split("\n## ", 1)[0]
    for want in ("--bad-rows", "`row_count`", "batchgate audit", "--min-hold", "`not_after_day`", "is always",
                 "experimental", "can change a verdict", "format 5", "90"):
        assert want in entry, want
    assert not re.search(r"\b(first|novel|new method)\b", entry, re.I)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for want in ("--bad-rows", "batchgate audit", "`row_count`", "--min-hold", "`not_after_day`", "is always",
                 "more rows than"):
        assert want in readme, want
    assert "@v0.5.0" not in readme and "@v0.5.0" not in (ROOT / "examples" / "github-workflow.yml").read_text(encoding="utf-8")
    table = [ln for ln in readme.splitlines() if ln.startswith("| `row_count`") or ln.startswith("| `not_after_day`")]
    assert len(table) == 2 and all("experimental" in ln for ln in table), table
    for word in ("first library", "new method that", "used by"):
        assert word not in readme.lower()
    assert "row_count" in G.__doc__ and "not_after_day" in R.__doc__ and "constant" in R.__doc__
    hold = [ln for ln in readme.splitlines() if "--min-hold" in ln or "min_hold" in ln]
    assert not any("every kind" in ln for ln in hold)             # it widens some kinds of rule, and the README says which
    assert "Growth in rows alone no longer blocks" not in readme and "no longer blocks clean batches" not in entry
    assert "judged as before" not in readme and "judged as before" not in entry       # fewer rows still count; the limits moved
    assert any("--bad-rows" in ln and "exit" in ln.lower() and "2" in ln for ln in readme.splitlines())
