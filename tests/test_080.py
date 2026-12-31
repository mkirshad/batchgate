"""0.8.0, the fixes: eleven small faults, each with its test, and the checks on GitHub.

A rules file written by 0.7.0 keeps the verdicts 0.7.0 gave (the files are in tests/data/compat). Nothing in this
file depends on which checks a fit switches on unasked: where it matters the fit says `skip` or `add`.
"""
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import batchgate
from batchgate import Gate
from batchgate import added as A
from batchgate import cli as C
from batchgate import drift as D
from batchgate import rules as R
from batchgate.gate import as_day
from test_060 import COMPAT, COMPAT_DAY, COMPAT_REFS, ask, compat_cases, notes, run, same_verdict
from test_070 import AT, from_pandas, lines
from test_gate import DAY, REFS, STORES, batch, history

ROOT = Path(__file__).resolve().parents[1]
CITY = "The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness"
ABSENT = "always-present values absent"
PANDAS_1 = int(pd.__version__.split(".")[0]) < 2


def make():
    """tests/data/compat/make.py: the history and the cases the stored rules files were written from."""
    spec = importlib.util.spec_from_file_location("compat_make", COMPAT / "make.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def stored(name):
    return json.loads((COMPAT / name).read_text(encoding="utf-8"))


def by_presence(v, level=None):
    return [b for b in v.breaks if b.source == "presence" and (level is None or b.level == level)]


@pytest.fixture(scope="module")
def plain():
    return Gate.fit(history(), refs=REFS, skip=["presence"])


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """History, a good batch and one with a broken sum, the stores table and frozen rules."""
    d = tmp_path_factory.mktemp("eight")
    pd.concat([df for _, df in history()]).to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    batch(seed=99).to_csv(d / "good.csv", index=False)
    bad = batch(seed=99)
    bad.loc[:600, "tax"] = 0.0
    bad.to_csv(d / "bad.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    fit = ["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "--ref", ref, "-o"]
    assert run(fit + [str(d / "rules.json")]) == 0
    return {"dir": d, "ref": ref, "fit": fit, "rules": str(d / "rules.json"), "good": str(d / "good.csv"), "bad": str(d / "bad.csv"), "tail": ["--ref", ref, "--day", DAY]}


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(C, "_now", lambda: AT)


# ================================================================ rules files written by 0.7.0

@pytest.mark.parametrize("version", ["0.7.0", "0.7.0-add", "0.7.0-presence"])
def test_a_rules_file_of_0_7_0_gives_the_verdicts_0_7_0_gave(version):
    g = Gate.load(COMPAT / ("rules-%s.json" % version))
    want = stored("verdicts-%s.json" % version)
    cs = compat_cases()
    assert sorted(want) == sorted(list(cs) + ["lost_column", "no_day"])
    for name, w in want.items():
        same_verdict(ask(g, name, cs), w, name)


@pytest.mark.parametrize("version", ["0.7.0", "0.7.0-add", "0.7.0-presence"])
def test_a_rules_file_of_0_7_0_saved_again_is_the_same_file(version, tmp_path):
    src = COMPAT / ("rules-%s.json" % version)
    Gate.load(src).save(tmp_path / "again.json")
    assert json.loads((tmp_path / "again.json").read_text(encoding="utf-8")) == json.loads(src.read_text(encoding="utf-8"))


# ================================================================ fix 1: a day given as a whole number

@pytest.mark.parametrize("day", [20240210, 20240210.0, np.int64(20240210), np.float64(20240210)])
def test_a_whole_number_of_eight_digits_that_is_a_date_is_read_as_that_date(plain, day):
    assert as_day(day) == pd.Timestamp("2024-02-10")
    b = batch(seed=41)
    assert plain.check(b, day, REFS).to_dict() == plain.check(b, "2024-02-10", REFS).to_dict()
    assert not plain.check(b, day, REFS).block                      # until 0.7.0: read as 1 January 1970, and blocked


@pytest.mark.parametrize("number", [1711929600000000000, 0, 86400 * 10 ** 9, 20241301, 20240230, 2024021, 202402100,
                                    -20240210, 20240210.5])
def test_every_other_number_is_read_as_before(number):
    assert as_day(number) == pd.Timestamp(number).normalize()


def test_history_may_give_its_days_as_whole_numbers():
    hist = [(20240101 + i, batch(d, n=300, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))]
    g = Gate.fit(hist, refs=REFS)
    assert (g.fitted["first_day"], g.fitted["last_day"]) == ("2024-01-01", "2024-01-10")
    assert [r for r in g.rules if r["type"] == "batch_day"]


# ================================================================ fix 2: a branch of the drift log that never ran

def test_a_metric_the_batch_lacks_gives_no_z_as_before(plain):
    b = batch(seed=42)
    z = plain.drift.zscores(b.drop(columns=["net"]))
    assert z["net.mean"] == 0 and z["net.complete"] == 0 and z.max() < 1e5
    assert "1e6" not in inspect.getsource(D)


# ================================================================ fix 3: resend_hash says when it did not run

def test_a_note_says_that_resend_hash_did_not_run_and_why(plain):
    b = batch(seed=43)
    v = plain.check(b.drop(columns=["channel"]), DAY, REFS)
    (note,) = [n for n in notes(v, "batch") if n.rule.startswith("resend_hash did not run")]
    assert "channel" in note.rule and "store" not in note.rule and (note.rate, note.rows) == (0.0, None)
    assert v.block and sum(b.level == "clear" for b in v.breaks) == 2         # the two rules that read the column
    assert not [n for n in notes(plain.check(b, DAY, REFS)) if "resend_hash" in n.rule]
    assert "resend_hash did not run" in str(v)


def test_no_such_note_without_the_check_or_for_an_empty_batch(plain):
    off = Gate.fit(history(), refs=REFS, skip=["resend_hash"])
    b = batch(seed=43)
    assert not [n for n in off.check(b.drop(columns=["channel"]), DAY, REFS).breaks if "resend_hash" in n.rule]
    assert not plain.check(b.iloc[:0], DAY, REFS).breaks


def test_an_earlier_rules_file_gives_the_note_too_and_its_verdict_stays():
    g = Gate.load(COMPAT / "rules-0.6.0.json")
    v = ask(g, "lost_column", compat_cases())
    assert [n for n in notes(v, "batch") if n.rule.startswith("resend_hash did not run") and "tax" in n.rule]
    same_verdict(v, stored("verdicts-0.6.0.json")["lost_column"], "lost_column")


# ================================================================ fix 4: a batch with rows and no columns

def test_a_batch_with_rows_and_no_columns_is_blocked_on_every_pandas(plain):
    """pandas 3.1 blocked it; pandas 3.0 stopped with an error from numpy."""
    empty = pd.DataFrame(index=range(5))
    v = plain.check(empty, DAY, REFS)
    reads = [r for r in plain.rules if R.columns(r)]
    assert v.block and v.reasons[0] == "%d rule(s) clearly broken" % len(reads)
    assert all(b.rule.endswith("(column missing)") for b in v.breaks if b.level == "clear")
    assert plain.bad_rows(empty, DAY, REFS).shape == (0, 2)
    assert plain.check(pd.DataFrame(index=range(2000)), DAY, REFS).reasons == v.reasons[:1]      # no drift on rows then


# ================================================================ fix 5: a report that cannot be written

def failing_report(tmp_path):
    """A --report path that cannot be written: a folder stands where the file should be."""
    path = tmp_path / "report.json"
    path.mkdir()
    return str(path)


@pytest.mark.parametrize("name, word, reached", [("bad", "BLOCK", "block"), ("good", "PASS", "pass")])
def test_a_report_that_cannot_be_written_is_an_error_line_that_says_what_was_reached(files, tmp_path, capsys, clock,
                                                                                    name, word, reached):
    log = tmp_path / "v.jsonl"
    code = run(["check", files[name], "-r", files["rules"]] + files["tail"] + ["--log", str(log),
                                                                             "--report", failing_report(tmp_path)])
    said = capsys.readouterr()
    assert code == 2 and said.out.startswith(word)                 # the exit code of 0.7.0; the verdict was printed
    (e,) = lines(log)
    assert list(e) == ["batchgate", "at", "batch", "rules", "day", "verdict", "block", "error", "reached"]
    assert e["verdict"] == "error" and e["block"] is None and e["reached"] == reached
    assert e["error"].startswith("the report could not be written") and "report.json" in e["error"]
    assert e["day"] == DAY and e["batch"] == name + ".csv"
    assert run(["log", str(log)]) == 0
    out = capsys.readouterr().out
    assert "1 check: 0 passed, 0 blocked, 1 could not run" in out and "ERROR" in out and DAY in out
    assert "no rule was broken or noted" in out


def test_the_line_is_written_once_also_when_the_error_report_fails_too(files, tmp_path, capsys, clock, monkeypatch):
    def fails(paths, r):
        raise OSError("disk full")
    monkeypatch.setattr(C, "write_reports", fails)
    log = tmp_path / "v.jsonl"
    code = run(["check", files["bad"], "-r", files["rules"]] + files["tail"] + ["--log", str(log), "--report",
                                                                              str(tmp_path / "r.json")])
    capsys.readouterr()
    (e,) = lines(log)
    assert code == 2 and e["verdict"] == "error" and e["reached"] == "block" and "disk full" in e["error"]


def test_bad_rows_that_cannot_be_written_leave_the_verdict_line_as_it_is(files, tmp_path, capsys, clock, monkeypatch):
    def fails(path, rows):
        raise OSError("disk full")
    monkeypatch.setattr(C, "write_bad_rows", fails)
    log = tmp_path / "v.jsonl"
    code = run(["check", files["bad"], "-r", files["rules"]] + files["tail"] + ["--log", str(log), "--bad-rows",
                                                                              str(tmp_path / "rows.csv")])
    capsys.readouterr()
    (e,) = lines(log)
    assert code == 1 and e["verdict"] == "block" and "reached" not in e


def test_the_verdict_line_is_written_after_the_reports(files, tmp_path, capsys, clock, monkeypatch):
    log, seen = tmp_path / "v.jsonl", []
    write = C.write_reports

    def watched(paths, r):
        seen.append(log.exists())
        write(paths, r)
    monkeypatch.setattr(C, "write_reports", watched)
    assert run(["check", files["good"], "-r", files["rules"]] + files["tail"] + ["--log", str(log), "--report",
                                                                               str(tmp_path / "r.json")]) == 0
    capsys.readouterr()
    assert seen == [False] and lines(log)[0]["verdict"] == "pass"


# ================================================================ fix 6: the day in the line of a check that could not run

def test_a_check_that_could_not_run_shows_its_day(files, tmp_path, capsys, clock):
    log = tmp_path / "v.jsonl"
    assert run(["check", str(tmp_path / "no-such.csv"), "-r", files["rules"]] + files["tail"] + ["--log", str(log)]) == 2
    assert run(["check", str(tmp_path / "no-such.csv"), "-r", files["rules"], "--log", str(log)]) == 2
    assert run(["check", files["good"], "-r", files["rules"], "--day", "no day at all", "--log", str(log)]) == 2
    assert run(["check", files["good"], "-r", files["rules"], "--day", "2024Q1", "--report", "r.txt", "--log", str(log)]) == 2
    capsys.readouterr()
    assert [e["day"] for e in lines(log)] == [DAY, None, None, "2024-01-01"]
    assert all(list(e) == ["batchgate", "at", "batch", "rules", "day", "verdict", "block", "error"] for e in lines(log))
    assert run(["log", str(log)]) == 0
    out = capsys.readouterr().out
    assert len([x for x in out.splitlines() if DAY in x and "ERROR" in x]) == 1
    assert len([x for x in out.splitlines() if "no day" in x and "ERROR" in x]) == 2


# ================================================================ fix 7: odd quarter texts as the day

@pytest.mark.parametrize("text, day", [(" 1Q1", "2001-01-01"), ("1Q1 ", "2001-01-01"), ("1Q-5", "1995-01-01"),
                                       ("1Q+5", "2005-01-01"), ("+5Q1", "2005-01-01"), (" 5Q3", "2005-07-01"),
                                       ("5 Q3", "2005-07-01"), ("3Q 5", "2005-07-01"), ("3Q--5", "1995-07-01"),
                                       (" 4-Q3", "2004-07-01"), ("1q-5", "1995-01-01"), ("3Q-05", "2005-07-01")])
def test_an_odd_quarter_text_is_read_as_before_and_without_a_warning(text, day):
    """What pandas read as a quarter beyond the plain forms. pandas 3.1 warns for each and will stop reading them."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert as_day(text) == pd.Timestamp(day)
    assert from_pandas(caught) == []


@pytest.mark.parametrize("bad", ["3Q 2014", "2014 Q3", "1Q-14 ", "Q214", "2014Q", "1Q1Q1", "5Q14", "14Q0", "4Q0000"])
def test_what_was_no_quarter_is_still_refused_without_a_warning(bad):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError):
            as_day(bad)
    assert from_pandas(caught) == []


# ================================================================ fix 8: quarters in a --split-by column

def quarterly(path, form="{y}Q{q}"):
    rng = np.random.default_rng(0)
    rows = [{"quarter": form.format(y=y, q=q), "store": int(rng.integers(1, 5)), "amount": float(rng.gamma(2, 40))}
            for y in range(2014, 2017) for q in range(1, 5) for _ in range(60)]
    pd.DataFrame(rows).to_csv(path, index=False)
    return str(path)


@pytest.mark.parametrize("form", ["{y}Q{q}", "{y}q{q}", "{y}-Q{q}", "{q}Q{y}"])
def test_fit_splits_by_a_column_of_quarters_without_a_warning(tmp_path, capsys, form):
    hist = quarterly(tmp_path / "h.csv", form)
    assert run(["fit", hist, "--split-by", "quarter", "-o", str(tmp_path / "r.json")]) == 0
    said = capsys.readouterr()
    assert "warning" not in said.err.lower(), said.err
    assert "learned from 12 batches" in said.out
    fitted = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["fitted"]
    assert (fitted["first_day"], fitted["last_day"]) == ("2014-01-01", "2016-10-01")


def test_audit_splits_by_a_column_of_quarters_without_a_warning(tmp_path, capsys):
    hist = quarterly(tmp_path / "h.csv")
    assert run(["fit", hist, "--split-by", "quarter", "-o", str(tmp_path / "r.json")]) == 0
    capsys.readouterr()
    assert run(["audit", str(tmp_path / "r.json"), hist, "--split-by", "quarter"]) == 0
    said = capsys.readouterr()
    assert "warning" not in said.err.lower() and "on 12 batches" in said.out


def test_a_split_by_column_of_dates_is_split_as_before(files, capsys):
    """The fixture was split by a column of dates with times: one batch per day, and the day rule learned."""
    g = Gate.load(files["rules"])
    assert g.fitted["batches"] == 30 and (g.fitted["first_day"], g.fitted["last_day"]) == ("2024-01-01", "2024-01-30")
    assert [r for r in g.rules if r["type"] == "batch_day"]


def test_a_check_reads_a_quarter_column_itself_and_asks_pandas_for_no_quarter(tmp_path, capsys):
    """The rules hold `quarter` as a date; the batch brings it as text. pandas 3.1 warns that it will stop reading
    such a text, so the check must not ask it to."""
    hist = quarterly(tmp_path / "h.csv")
    assert run(["fit", hist, "--split-by", "quarter", "-o", str(tmp_path / "r.json")]) == 0
    capsys.readouterr()
    g = Gate.load(tmp_path / "r.json")
    df = pd.read_csv(hist)
    b = df[df.quarter == "2016Q4"].reset_index(drop=True)
    b["amount"] += 1.0                                              # not the rows of a past batch
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.filterwarnings("ignore", message="np.find_common_type")     # pandas 1.5 of itself, on numpy 1.25+
        v = g.check(b, "2016Q4")
        late = g.check(b.assign(quarter="2016q3"), "2016Q4")
        odd = g.check(b.assign(quarter=["2016Q5"] * 3 + ["2016Q4"] * (len(b) - 3)), "2016Q4")
    assert not v.block and not v.breaks, str(v)
    assert late.block and [x.rule for x in late.breaks if x.level == "clear"] == ["date(quarter) = batch day"]
    assert [x.rule for x in odd.breaks if "holds dates" in x.rule] == ["quarter holds dates"], str(odd)     # no fifth quarter


def test_a_check_reads_a_quarter_column_on_the_command_line_without_a_warning(tmp_path, capsys):
    hist = quarterly(tmp_path / "h.csv")
    assert run(["fit", hist, "--split-by", "quarter", "-o", str(tmp_path / "r.json")]) == 0
    df = pd.read_csv(hist)
    b = df[df.quarter == "2016Q4"].reset_index(drop=True)
    b["amount"] += 1.0
    b.to_csv(tmp_path / "b.csv", index=False)
    capsys.readouterr()
    assert run(["check", str(tmp_path / "b.csv"), "-r", str(tmp_path / "r.json"), "--day", "2016Q4"]) == 0
    assert "warning" not in capsys.readouterr().err.lower()


def shipped(day, seed, n=400):
    rng = np.random.default_rng(seed)
    t = pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s")
    return pd.DataFrame({"t": t, "ship": t.normalize() + pd.to_timedelta(rng.integers(1, 9, n), unit="D"),
                         "id": np.arange(n) + seed * 100000, "net": rng.gamma(2.0, 40.0, n).round(2)})


@pytest.mark.parametrize("kind", [object, "str"])
def test_a_quarter_among_the_days_of_a_date_column_is_judged_as_until_0_7_0(kind):
    """The rules hold `ship` as a date and the batch brings it as text. pandas 2 and later read such a column by the
    form of its first value, so 0.7.0 refused a quarter further down a column of days and read the whole column when
    a quarter came first. Both verdicts were checked against 0.7.0 from PyPI; reading the first case would turn a
    block into a pass. pandas 1.5 reads each text on its own, so there the quarter further down is a date, with 0.7.0
    as with this code."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        g = Gate.fit([(d, shipped(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))])
    b = shipped("2024-01-13", 50)
    b["ship"] = b["ship"].dt.strftime("%Y-%m-%d").astype(object)
    down, top = b.copy(), b.copy()
    down.loc[down.index[200:240], "ship"] = "2024Q2"
    top.loc[top.index[:40], "ship"] = "2024Q1"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        clean = g.check(b.astype({"ship": kind}), "2024-01-13")
        v = g.check(down.astype({"ship": kind}), "2024-01-13")
        w = g.check(top.astype({"ship": kind}), "2024-01-13")
    assert not clean.block and not clean.breaks, str(clean)
    if PANDAS_1:
        assert not v.block and not v.breaks, str(v)                                               # read: 1 April
    else:
        assert v.block and sorted((x.rule, x.level, x.rows) for x in v.breaks) == [
            ("ship holds dates", "clear", 40), ("ship never empty", "clear", 40)], str(v)
    assert [(x.rule, x.level, x.rows) for x in w.breaks] == [("t <= ship", "clear", 40)], str(w)    # read: 1 January


@pytest.mark.parametrize("kind", [object, "str"])
def test_a_column_is_read_as_pandas_reads_it_by_its_first_value(kind):
    """What `fit --split-by` and a check ask of a text column, compared with plain pandas (the call of 0.7.0): the
    same days, the same refusal, and no warning. From pandas 2 on a quarter further down a column of days is no date;
    pandas 1.5 reads each text on its own, so there it is one."""
    from batchgate.gate import read_days
    top = pd.Series([None, "2024Q2", "2024-02-01 10:00", "2024Q3"], dtype=kind, index=[5, 5, 7, 8])
    down = pd.Series([None, "2024-02-01", "2024Q2"], dtype=kind)
    odd = pd.Series(["2024-02-01", "2024Q5"], dtype=kind)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                                      # pandas 3.1 warns for each quarter
        plain = [str(x) for x in pd.to_datetime(down, errors="coerce")]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert [str(x) for x in read_days(top)] == ["NaT", "2024-04-01 00:00:00", "2024-02-01 10:00:00", "2024-07-01 00:00:00"]
        assert [str(x) for x in read_days(down, errors="coerce")] == plain
        assert plain == ["NaT", "2024-02-01 00:00:00", "2024-04-01 00:00:00" if PANDAS_1 else "NaT"]
        if PANDAS_1:
            assert [str(x) for x in read_days(down)] == plain
        else:
            with pytest.raises(ValueError):
                read_days(down)
        assert [str(x) for x in read_days(odd, errors="coerce")] == ["2024-02-01 00:00:00", "NaT"]
        with pytest.raises(ValueError):
            read_days(odd)


ODD_FIRST = {       # a text column that begins with a quarter: the values, and the days plain pandas reads from them
    "an impossible quarter, then days written 20240101": (["2016Q5", "20240101", "20240102"], [None, "01", "02"]),
    "an impossible quarter, then days in two forms": (["2016Q5", "2024-01-15 00:00:00", "2024-01-16", "17 Jan 2024"],
                                                      [None, "15", "16", "17"]),
    "an empty cell of pandas' own kinds": (["2024Q1", pd.NaT, "2024-01-16", pd.NA, None], ["01", None, "16", None, None]),
}


@pytest.mark.parametrize("name", sorted(ODD_FIRST))
def test_the_days_below_an_odd_first_value_are_read_as_plain_pandas_reads_them(name):
    """Found on pandas 1.5 and 3 before 0.8.0 was out. An impossible quarter in the first row is no date; the rows
    below it are read as plain pandas (the call of 0.7.0) reads them, each text on its own. Before the fix pandas 1.5
    took days written 20240101 for time spans and emptied the column, pandas 2 and 3 guessed the form from the second
    row and refused a day in another form, and pandas 1.5 stopped on pd.NaT."""
    from batchgate.gate import read_days
    vals, days = ODD_FIRST[name]
    s = pd.Series(vals, dtype=object)
    want = ["NaT" if d is None else "2024-01-%s 00:00:00" % d for d in days]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                      # plain pandas says it could guess no form
        assert [str(x) for x in pd.to_datetime(s, errors="coerce")] == want
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert [str(x) for x in read_days(s, errors="coerce")] == want
        if "impossible" in name:
            with pytest.raises(ValueError):
                read_days(s)
        else:
            assert [str(x) for x in read_days(s)] == want


def test_an_impossible_quarter_in_the_first_row_does_not_block_the_days_below_it():
    """The verdicts of 0.7.0 from PyPI, on pandas 1.5.3 and on pandas 3.1.2, for a batch whose first row holds 2024Q5
    in a date column: that one row is a slight break, and the batch passes."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        g = Gate.fit([(d, shipped(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))])
    b = shipped("2024-01-13", 50)
    true = b["ship"]
    numbers, forms, timed = (true.dt.strftime("%Y%m%d").astype(object), true.dt.strftime("%Y-%m-%d").astype(object),
                             true.dt.strftime("%Y-%m-%d").astype(object))
    forms.iloc[200:] = true.iloc[200:].dt.strftime("%d %b %Y")
    timed.iloc[1] = true.iloc[1].strftime("%Y-%m-%d 00:00:00")
    for col in (numbers, forms, timed):
        col.iloc[0] = "2024Q5"
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            v = g.check(b.assign(ship=col), "2024-01-13")
        assert not v.block and sorted((x.rule, x.level, x.rows) for x in v.breaks) == [
            ("ship holds dates", "slight", 1), ("ship never empty", "slight", 1)], str(v)


BESIDE = {      # what else a column of objects may hold below a first quarter
    "a number": ["2024-01-15", "2024-01-16", "2024-01-17", 5],
    "texts with a time zone": ["2024-01-15T00:00:00+05:00", "2024-01-16T00:00:00+05:00"],
    "a Timestamp with a time zone": ["2024-01-15", pd.Timestamp("2024-01-16", tz="UTC")],
    "a Timestamp": ["2024-01-15", pd.Timestamp("2024-01-16")],
}


@pytest.mark.parametrize("name", sorted(BESIDE))
def test_a_number_or_a_time_zone_below_a_first_quarter_is_read_as_plain_pandas_reads_it(name):
    """Found before 0.8.0 was out. The quarter is handed to pandas as the text of its day, so pandas meets what it met
    in 0.7.0: a column of texts with a number or a time zone among them, which each pandas reads in its own way (the
    number as nanoseconds after 1970; the time zones as a column with a zone, as an error, or not at all). As a
    Timestamp among the texts the quarter changed that reading, and on pandas 1.5 a batch that 0.7.0 blocked passed."""
    from batchgate.gate import read_days
    s = pd.Series(["2024Q1"] + BESIDE[name], dtype=object)

    def read(f):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")              # pandas 2 warns of mixed time zones, with 0.7.0 too
            try:
                r = f(s)
            except Exception as e:                       # noqa: BLE001
                return type(e).__name__
        return str(r.dtype), [str(x) for x in r][1:]     # a column that pandas leaves unread shows the quarter's day

    assert read(lambda x: read_days(x, errors="coerce")) == read(lambda x: pd.to_datetime(x, errors="coerce"))
    assert read(read_days) == read(pd.to_datetime)
    if name == "a number":
        assert read(read_days)[1] == ["2024-01-15 00:00:00", "2024-01-16 00:00:00", "2024-01-17 00:00:00",
                                      "1970-01-01 00:00:00.000000005"]


def test_a_number_below_a_first_quarter_blocks_as_in_0_7_0():
    """The verdict of 0.7.0 on pandas 1.5.3, 2.3.3 and 3.1.2: the four numbers are read as moments of 1 January 1970,
    which are before `t`, and with the quarter's own row that is five rows where the order of the dates is broken."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        g = Gate.fit([(d, shipped(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))])
    b = shipped("2024-01-13", 50)
    ship = b["ship"].dt.strftime("%Y-%m-%d").astype(object)
    ship.iloc[0] = "2024Q1"
    ship.iloc[[50, 150, 250, 350]] = 5
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        v = g.check(b.assign(ship=ship), "2024-01-13")
    assert v.block and [(x.rule, x.level, x.rows) for x in v.breaks] == [("t <= ship", "clear", 5)], str(v)


# ================================================================ fix 12: whole-number days in a column (20240401)

def numbered(day, seed, n=600):
    """Invoices that carry their day as a whole number, as many warehouses store it."""
    b = batch(day, n=n, seed=seed)
    b.insert(0, "day", int(pd.Timestamp(day).strftime("%Y%m%d")))
    return b


@pytest.fixture(scope="module")
def by_number(tmp_path_factory):
    d = tmp_path_factory.mktemp("numbered")
    pd.concat([numbered(day, i) for i, day in enumerate(pd.date_range("2024-03-17", periods=20))]).to_csv(
        d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    return {"dir": d, "hist": str(d / "hist.csv"), "ref": ref, "rules": str(d / "rules.json"),
            "fit": ["fit", str(d / "hist.csv"), "--split-by", "day", "--ref", ref, "-o", str(d / "rules.json"),
                    "--skip", "presence"]}


def test_fit_splits_by_a_column_of_whole_number_days(by_number, capsys):
    """0.7.0 read 20240401 as a moment in 1970, found one batch and refused."""
    assert run(by_number["fit"]) == 0
    said = capsys.readouterr()
    assert "learned from 20 batches" in said.out and "warning" not in said.err.lower()
    g = Gate.load(by_number["rules"])
    assert (g.fitted["batches"], g.fitted["first_day"], g.fitted["last_day"]) == (20, "2024-03-17", "2024-04-05")
    assert sorted(R.describe(r) for r in g.rules if r["type"] == "batch_day") == [
        "date(day) = batch day", "date(invoice_time) = batch day"]
    assert g.kinds["day"] == "time"                                 # a day, not a code with twenty values


def test_a_check_reads_the_whole_number_days_of_a_batch_as_days(by_number, tmp_path, capsys):
    assert run(by_number["fit"]) == 0
    tail = ["-r", by_number["rules"], "--ref", by_number["ref"], "--day", "20240406", "--report", str(tmp_path / "r.json")]
    numbered("2024-04-06", 99).to_csv(tmp_path / "good.csv", index=False)
    assert run(["check", str(tmp_path / "good.csv")] + tail) == 0
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["breaks"] == []
    late = numbered("2024-04-06", 99)
    late.loc[:99, "day"] = 20240405                                 # a hundred rows of the day before
    late.to_csv(tmp_path / "late.csv", index=False)
    assert run(["check", str(tmp_path / "late.csv")] + tail) == 1
    r = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert [b["rule"] for b in r["breaks"] if b["level"] == "clear"] == ["date(day) = batch day"]
    wrong = numbered("2024-04-06", 99)
    wrong.loc[:99, "day"] = 20240431                                # no such day
    wrong.to_csv(tmp_path / "wrong.csv", index=False)
    assert run(["check", str(tmp_path / "wrong.csv")] + tail) == 1
    r = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert "day holds dates" in [b["rule"] for b in r["breaks"]]
    capsys.readouterr()


def test_whole_number_days_with_an_empty_cell_are_days_too(by_number, tmp_path, capsys):
    """One empty cell makes the column decimal numbers when the file is read (20240317.0)."""
    df = pd.read_csv(by_number["hist"])
    df["day"] = df["day"].astype("float64")
    df.loc[5, "day"] = np.nan
    df.to_csv(tmp_path / "gap.csv", index=False)
    assert "20240317.0" in (tmp_path / "gap.csv").read_text(encoding="utf-8")
    assert run(["fit", str(tmp_path / "gap.csv"), "--split-by", "day", "--ref", by_number["ref"], "-o",
                str(tmp_path / "r.json")]) == 0
    assert "learned from 20 batches" in capsys.readouterr().out
    g = Gate.load(tmp_path / "r.json")
    assert (g.fitted["first_day"], g.fitted["last_day"]) == ("2024-03-17", "2024-04-05")


def test_audit_splits_by_a_column_of_whole_number_days(by_number, capsys):
    assert run(by_number["fit"]) == 0
    capsys.readouterr()
    assert run(["audit", by_number["rules"], by_number["hist"], "--split-by", "day", "--ref", by_number["ref"]]) == 0
    assert "on 20 batches" in capsys.readouterr().out


def test_audit_gives_a_check_the_whole_number_days_as_a_nightly_file_brings_them(by_number, tmp_path, capsys):
    """Rules learned from one file a day hold the column as a number. audit, splitting one file by that column, must
    hand each day to the check as the nightly file would bring it, not as dates the rules never saw."""
    days = list(pd.date_range("2024-03-17", periods=20))
    files = []
    for i, day in enumerate(days):
        files.append(str(tmp_path / ("%s.csv" % day.date())))
        numbered(day, i).to_csv(files[-1], index=False)
    rules = str(tmp_path / "by-file.json")
    assert run(["fit"] + files + ["--ref", by_number["ref"], "-o", rules, "--skip", "presence"]) == 0
    g = Gate.load(rules)
    assert g.schema["day"] == "number"
    a = C._parser().parse_args(["audit", rules, by_number["hist"], "--split-by", "day", "--ref", by_number["ref"]])
    read = C._read_history(a)
    assert [d for d, _ in read] == days
    assert all(pd.api.types.is_integer_dtype(b["day"]) for _, b in read)
    assert [int(b["day"].iloc[0]) for _, b in read] == [int(d.strftime("%Y%m%d")) for d in days]
    by_file = g.audit([(d, numbered(d, i)) for i, d in enumerate(days)], REFS)
    by_column = g.audit(read, REFS)
    assert by_column == by_file
    assert not [r for r in by_column["rules"] if r["broken"]]
    a = C._parser().parse_args(by_number["fit"])                    # fit still learns the column as dates
    assert all(str(b["day"].dtype).startswith("datetime64") for _, b in C._read_history(a))
    capsys.readouterr()


def test_a_column_of_whole_numbers_that_are_not_days_is_read_as_it_was(by_number, tmp_path, capsys):
    """Order numbers are no days: pandas reads them as moments of one day in 1970, as before, and fit refuses one
    batch. A column that only partly holds days is no column of days either."""
    assert run(["fit", by_number["hist"], "--split-by", "order_id", "-o", str(tmp_path / "r.json")]) == 2
    assert "at least 5 past batches" in capsys.readouterr().err
    df = pd.read_csv(by_number["hist"])
    df.loc[0, "day"] = 7
    df.to_csv(tmp_path / "part.csv", index=False)
    assert run(["fit", str(tmp_path / "part.csv"), "--split-by", "day", "-o", str(tmp_path / "r.json")]) == 2
    assert "at least 5 past batches" in capsys.readouterr().err


def test_a_whole_number_of_eight_digits_that_is_no_date_is_refused_by_fit(by_number, tmp_path, capsys):
    """Every value has the shape of a day, one names the 31st of April: fit says which, as it does for a text that
    is no date."""
    df = pd.read_csv(by_number["hist"])
    df.loc[0, "day"] = 20240431
    df.to_csv(tmp_path / "wrong.csv", index=False)
    assert run(["fit", str(tmp_path / "wrong.csv"), "--split-by", "day", "-o", str(tmp_path / "r.json")]) == 2
    assert "20240431" in capsys.readouterr().err and not (tmp_path / "r.json").exists()


def test_the_python_api_reads_a_batchs_whole_number_days_where_the_rules_hold_dates():
    """History with a date column, as a warehouse table gives it; the batch brings the same column as 20240406."""
    hist = []
    for i, day in enumerate(pd.date_range("2024-03-17", periods=20)):
        b = batch(day, n=600, seed=i)
        b.insert(0, "day", day)
        hist.append((day, b))
    g = Gate.fit(hist, refs=REFS, skip=["presence"])
    v = g.check(numbered("2024-04-06", 99), 20240406, REFS)
    assert not v.block and not v.breaks, str(v)
    late = numbered("2024-04-06", 99)
    late.loc[:99, "day"] = 20240405
    assert [b.rule for b in g.check(late, 20240406, REFS).breaks if b.level == "clear"] == ["date(day) = batch day"]


# ================================================================ a value the terminal cannot show

def test_a_value_the_terminals_encoding_cannot_show_is_escaped_and_the_verdict_stands(tmp_path):
    """presence names values of the data in the verdict. On a Windows terminal (cp1252) an Urdu name could not be
    printed, and the check ended with exit code 2 and no verdict."""
    names = {"N": "\u0634\u0645\u0627\u0644", "S": "\u062c\u0646\u0648\u0628", "E": "East", "W": "West"}

    def urdu(day, seed):
        b = batch(day, n=600, seed=seed)
        b["region"] = b["region"].map(names)
        return b

    pd.concat([urdu(d, i) for i, d in enumerate(pd.date_range("2024-03-17", periods=20))]).to_csv(
        tmp_path / "h.csv", index=False, encoding="utf-8")
    pd.DataFrame({"id": STORES}).to_csv(tmp_path / "stores.csv", index=False)
    b = urdu("2024-04-06", 99)
    b[b.region != names["N"]].to_csv(tmp_path / "b.csv", index=False, encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONPATH=str(ROOT))
    ref = "stores=%s:id" % (tmp_path / "stores.csv")

    def gate(*args):
        done = subprocess.run([sys.executable, "-m", "batchgate"] + list(args), env=env, capture_output=True)
        return done.returncode, done.stdout.decode("cp1252"), done.stderr.decode("cp1252")

    rules = str(tmp_path / "r.json")
    code, out, err = gate("fit", str(tmp_path / "h.csv"), "--split-by", "invoice_time", "--ref", ref, "-o", rules)
    assert code == 0, err
    code, out, err = gate("show", rules, "--values")
    assert code == 0 and "\\u0634\\u0645\\u0627\\u0644" in out, (out, err)
    code, out, err = gate("check", str(tmp_path / "b.csv"), "-r", rules, "--ref", ref, "--day", "2024-04-06")
    assert code == 1 and out.startswith("BLOCK"), (out, err)
    assert "region=\\u0634\\u0645\\u0627\\u0644 keeps at least" in out


# ================================================================ fix 9: an old rules file and a nullable number column

@pytest.mark.parametrize("version", ["0.3.1", "0.4.0", "0.5.0", "0.5.0-add", "0.6.0"])
def test_an_old_rules_file_checks_a_nullable_number_column_as_a_plain_one(version):
    """Before 0.6.0 a drift log had no way with infinite values in a nullable Float64 column: the check stopped."""
    g = Gate.load(COMPAT / ("rules-%s.json" % version))
    good = compat_cases()["good"].copy()
    good.loc[good.index[:3], "price"] = np.inf
    nullable = good.copy()
    nullable["price"] = nullable["price"].astype("Float64")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        alike(g.check(nullable, COMPAT_DAY, COMPAT_REFS), g.check(good, COMPAT_DAY, COMPAT_REFS))
        nullable.loc[nullable.index[5:9], "price"] = pd.NA               # with empty cells too
        good.loc[good.index[5:9], "price"] = np.nan
        alike(g.check(nullable, COMPAT_DAY, COMPAT_REFS), g.check(good, COMPAT_DAY, COMPAT_REFS))


def alike(v, w):
    """The same verdict; numbers may differ in their last digits (a nullable column is summed another way)."""
    assert (v.block, v.reasons, v.drift_metric) == (w.block, w.reasons, w.drift_metric), "%s\n%s" % (v, w)
    assert [(b.rule, b.level, b.source, b.rows) for b in v.breaks] == [(b.rule, b.level, b.source, b.rows) for b in w.breaks]
    assert [b.rate for b in v.breaks] == pytest.approx([b.rate for b in w.breaks])
    assert v.drift_z == pytest.approx(w.drift_z, rel=1e-9)


# ================================================================ fix 10: the Action can keep the verdict log

def test_the_action_has_a_log_input_and_passes_it_on():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert re.search(r"^  log:\s*$", text, re.M) and re.search(r"^\s+BG_LOG: \$\{\{ inputs\.log \}\}\s*$", text, re.M)
    assert re.search(r'if \[ -n "\$BG_LOG" \]; then args\+=\(--log "\$BG_LOG"\); fi', text)
    tried = (ROOT / ".github" / "workflows" / "action.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s+log: \S+\.jsonl\s*$", tried, re.M)       # and it is tried in the checks on GitHub


# ================================================================ fix 11: a share of values is not a share of rows

def test_the_share_of_absent_values_is_said_as_values():
    """A rules file of 0.7.0 with presence; the batch has no row of store 100, one of its 49 always-present values."""
    g = Gate.load(COMPAT / "rules-0.7.0-presence.json")
    good = compat_cases()["good"]
    v = g.check(good[good.store != 100].reset_index(drop=True), COMPAT_DAY, COMPAT_REFS)
    (absent,) = [x for x in str(v).splitlines() if ABSENT in x]
    assert "1 of 49" in absent and "% of values" in absent and "of rows" not in absent
    floor = [x for x in str(v).splitlines() if "keeps at least" in x]
    assert floor and all("of rows" in x for x in floor)             # those are shares of rows
    report = {"batchgate": batchgate.__version__, **v.to_dict()}
    (row,) = [x for x in C.markdown(report).splitlines() if ABSENT in x]
    assert "% of values" in row
    assert not [x for x in C.markdown(report).splitlines() if "keeps at least" in x and "of values" in x]
    (b,) = [b for b in v.to_dict()["breaks"] if ABSENT in b["rule"]]
    assert list(b) == ["rule", "rate", "tolerance", "level", "source", "floor", "rows"] and b["source"] == "presence"
    assert b["rate"] == pytest.approx(1 / 49)


def test_a_rule_break_is_still_said_as_rows(plain):
    bad = batch(seed=44)
    bad.loc[:300, "tax"] = 0.0
    text = str(plain.check(bad, DAY, REFS))
    assert "of values" not in text and re.search(r"\(\d+ rows, ", text)


# ================================================================ the checks on GitHub

def test_the_checks_run_on_every_promised_python_and_on_pandas_3_0():
    text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    for python in ("3.10", "3.11", "3.12", "3.13", "3.14"):
        assert 'python: "%s"' % python in text, python
    assert re.search(r'pandas: "pandas(<2|>=1\.5,<2)"', text) and re.search(r'pandas: "pandas(>=2,)?<3"', text)
    assert re.search(r'pandas: "pandas(>=3,<3\.1|>=3\.0,<3\.1|==3\.0\.\*)"', text)      # where fix 4 could fail
    assert 'pandas: "pandas>=3"' in text


