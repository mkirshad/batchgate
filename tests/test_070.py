"""0.7.0.

A verdict log, shown only: `batchgate check ... --log verdicts.jsonl` adds one line per check, and `batchgate log
verdicts.jsonl` shows the last checks and on how many of them each rule broke or was noted. It changes no verdict.

A note when the batch lacks a column that history had and no rule reads: until 0.7.0 such a batch passed without a word.

No warning from pandas 3.1: a quarter given as the day ("2014Q2") is read as before, without the warning.
"""
import datetime
import hashlib
import json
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
from batchgate import cli as C
from batchgate import rules as R
from batchgate.cli import main
from batchgate.gate import as_day
from test_060 import SUM, notes, run, varied
from test_gate import DAY, REFS, STORES, batch

ROOT = Path(__file__).resolve().parents[1]
AT = datetime.datetime(2026, 12, 26, 10, 11, 12, tzinfo=datetime.timezone.utc)
KEYS = ["batchgate", "at", "batch", "rules", "rules_id", "day", "rows", "verdict", "block", "reasons", "breaks", "drift"]
LACKING = "columns of history not in the batch: "


def lines(path):
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """History, a good batch, a bad one, one with a few bad rows and frozen rules, as files."""
    d = tmp_path_factory.mktemp("seven")
    hist = pd.concat([batch(day, n=500, seed=i) for i, day in enumerate(pd.date_range("2024-01-01", periods=12))])
    hist.to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    good = batch("2024-02-01", n=500, seed=99)
    good.to_csv(d / "good.csv", index=False)
    bad = good.copy()
    bad.loc[:150, "tax"] = 0.0
    bad.to_csv(d / "bad.csv", index=False)
    few = good.copy()
    few.loc[[7], "total"] += 1.0                                   # 1 row in 500: a note, not a break
    few.to_csv(d / "few.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    assert main(["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "-o", str(d / "rules.json"), "--ref", ref]) == 0
    return {"dir": d, "ref": ref, "rules": str(d / "rules.json"), "good": str(d / "good.csv"), "bad": str(d / "bad.csv"),
            "few": str(d / "few.csv"), "stores": str(d / "stores.csv"),
            "common": ["-r", str(d / "rules.json"), "--ref", ref, "--day", "2024-02-01"]}


@pytest.fixture
def clock(monkeypatch):
    """The time of a check is what batchgate.cli._now() says: a time in UTC that knows its zone."""
    monkeypatch.setattr(C, "_now", lambda: AT)


# ================================================================ check --log: one line per check

def test_check_log_adds_one_line_with_the_verdict_and_nothing_more(files, tmp_path, capsys, clock):
    log = tmp_path / "deep" / "verdicts.jsonl"                     # the folder is made
    assert run(["check", files["bad"]] + files["common"] + ["--log", str(log)]) == 1
    said = capsys.readouterr()
    assert said.out.startswith("BLOCK") and said.err == ""
    text = log.read_text(encoding="utf-8")
    assert text.endswith("\n") and text.count("\n") == 1          # one line, closed
    (e,) = lines(log)
    assert list(e) == KEYS
    assert e["batchgate"] == batchgate.__version__ and e["at"] == "2026-12-26T10:11:12Z"
    assert e["batch"] == "bad.csv" and e["rules"] == "rules.json" and e["day"] == "2024-02-01" and e["rows"] == 500
    assert e["rules_id"] == hashlib.sha256(Path(files["rules"]).read_bytes()).hexdigest()[:16]
    assert e["verdict"] == "block" and e["block"] is True and e["reasons"][0] == "1 rule(s) clearly broken"
    g = Gate.load(files["rules"])
    v = g.check(pd.read_csv(files["bad"]), "2024-02-01", REFS).to_dict()
    assert e["breaks"] == v["breaks"] and e["reasons"] == v["reasons"]
    assert e["drift"] == {"z": v["drift"]["z"], "metric": v["drift"]["metric"]}     # the largest z, not every part
    assert [b for b in e["breaks"] if b["rule"] == SUM and b["level"] == "clear" and b["rows"] > 100]


def test_check_log_appends_and_a_passing_check_is_a_line_too(files, tmp_path, capsys, clock):
    log = tmp_path / "verdicts.jsonl"
    for name, code in (("good", 0), ("bad", 1), ("few", 0)):
        assert run(["check", files[name]] + files["common"] + ["--log", str(log)]) == code
    a, b, c = lines(log)
    assert [x["verdict"] for x in (a, b, c)] == ["pass", "block", "pass"]
    assert [x["block"] for x in (a, b, c)] == [False, True, False]
    assert [x["batch"] for x in (a, b, c)] == ["good.csv", "bad.csv", "few.csv"]
    assert a["reasons"] == [] and not [x for x in a["breaks"] if x["level"] != "note"]
    assert [x for x in c["breaks"] if x["rule"] == SUM and x["level"] == "note" and x["rows"] == 1]
    assert len({x["rules_id"] for x in (a, b, c)}) == 1


def test_check_log_without_a_day_and_the_log_holds_no_row_of_the_batch(files, tmp_path, capsys, clock):
    log = tmp_path / "verdicts.jsonl"
    assert run(["check", files["bad"], "-r", files["rules"], "--ref", files["ref"], "--log", str(log)]) == 1
    (e,) = lines(log)
    assert e["day"] is None and e["verdict"] == "block"
    given = pd.read_csv(files["bad"], dtype=str)
    text = log.read_text(encoding="utf-8")
    assert not any(str(x) in text for x in given["order_id"].head(50))          # no key of a row
    assert not any(x in text for x in given["invoice_time"].head(50))           # no time of a row


def test_the_log_changes_no_verdict_no_output_and_no_report(files, tmp_path, capsys, clock):
    plain, logged = tmp_path / "plain.json", tmp_path / "logged.json"
    for name, code in (("good", 0), ("bad", 1), ("few", 0)):
        assert run(["check", files[name]] + files["common"] + ["--report", str(plain)]) == code
        without = capsys.readouterr()
        assert run(["check", files[name]] + files["common"] + ["--report", str(logged), "--log",
                                                                str(tmp_path / "v.jsonl")]) == code
        with_log = capsys.readouterr()
        assert with_log.out == without.out and with_log.err == without.err == ""
        assert json.loads(logged.read_text(encoding="utf-8")) == json.loads(plain.read_text(encoding="utf-8"))
    assert len(lines(tmp_path / "v.jsonl")) == 3


def test_a_log_that_cannot_be_written_is_a_warning_and_the_verdict_stands(files, tmp_path, capsys, clock):
    folder = tmp_path / "taken.jsonl"
    folder.mkdir()                                                 # a folder where the log should be
    for name, code, head in (("good", 0, "PASS"), ("bad", 1, "BLOCK")):
        assert run(["check", files[name]] + files["common"] + ["--log", str(folder)]) == code
        said = capsys.readouterr()
        assert said.out.startswith(head)
        assert said.err.startswith("batchgate: the log could not be written: ") and said.err.count("\n") == 1
        assert "Traceback" not in said.err


def test_the_log_must_end_in_jsonl_and_is_refused_before_the_batch_is_read(files, tmp_path, capsys):
    for name in ("verdicts.json", "verdicts.csv", "verdicts"):
        log = tmp_path / name
        assert run(["check", str(tmp_path / "no-such-batch.csv")] + files["common"] + ["--log", str(log)]) == 2
        err = capsys.readouterr().err
        assert "--log" in err and "must end in .jsonl" in err and "no-such-batch" not in err
        assert not log.exists()


def test_the_log_may_not_be_another_file_of_the_run(files, tmp_path, capsys):
    """A line added to the batch, the rules or a report would spoil that file."""
    batch_file = tmp_path / "batch.jsonl"                          # a batch may itself be a .jsonl file
    pd.read_csv(files["good"]).to_json(batch_file, orient="records", lines=True, date_format="iso")
    before = batch_file.read_bytes()
    assert run(["check", str(batch_file)] + files["common"] + ["--log", str(batch_file)]) == 2
    err = capsys.readouterr().err
    assert "--log" in err and "the batch" in err and batch_file.read_bytes() == before
    prev = tmp_path / "prev.jsonl"
    prev.write_bytes(before)
    assert run(["check", files["good"]] + files["common"] + ["--previous", str(prev), "--log", str(prev)]) == 2
    assert "the previous batch" in capsys.readouterr().err and prev.read_bytes() == before
    rules = tmp_path / "rules.jsonl"                               # rules under a name that ends in .jsonl
    rules.write_bytes(Path(files["rules"]).read_bytes())
    assert run(["check", files["good"], "-r", str(rules), "--ref", files["ref"], "--log", str(rules)]) == 2
    assert "the rules file" in capsys.readouterr().err and rules.read_bytes() == Path(files["rules"]).read_bytes()


def test_a_check_that_could_not_run_is_in_the_log_too(files, tmp_path, capsys, clock):
    """As a report says it. The line has no verdict to give: verdict "error", block null, and the message."""
    log = tmp_path / "verdicts.jsonl"
    assert run(["check", str(tmp_path / "no-such-batch.csv")] + files["common"] + ["--log", str(log)]) == 2
    assert "no-such-batch" in capsys.readouterr().err
    (e,) = lines(log)
    assert e["verdict"] == "error" and e["block"] is None and "no-such-batch" in e["error"]
    assert e["batchgate"] == batchgate.__version__ and e["at"] == "2026-12-26T10:11:12Z"
    assert e["batch"] == "no-such-batch.csv" and e["rules"] == "rules.json"
    assert "reasons" not in e and "breaks" not in e
    assert run(["check", files["good"]] + files["common"] + ["--log", str(log)]) == 0
    assert [x["verdict"] for x in lines(log)] == ["error", "pass"]


def test_one_check_is_one_line_also_when_a_report_fails_after_the_verdict(files, tmp_path, capsys, clock, monkeypatch):
    log = tmp_path / "verdicts.jsonl"

    def fails(paths, r):
        raise OSError("disk full")
    monkeypatch.setattr(C, "write_reports", fails)
    code = run(["check", files["bad"]] + files["common"] + ["--log", str(log), "--report", str(tmp_path / "r.json")])
    capsys.readouterr()
    assert code == 2                                               # as 0.6.0: the log does not change it
    (e,) = lines(log)
    assert e["verdict"] == "error" and e["reached"] == "block"     # since 0.8.0 the line agrees with the exit code


def test_the_time_of_a_check_is_in_utc():
    now = C._now()
    assert now.utcoffset() == datetime.timedelta(0)
    assert abs(now - datetime.datetime.now(datetime.timezone.utc)) < datetime.timedelta(seconds=5)


def test_the_log_may_not_be_a_ref_file(files, tmp_path, capsys):
    ref = tmp_path / "stores.jsonl"
    pd.read_csv(files["stores"]).to_json(ref, orient="records", lines=True)
    before = ref.read_bytes()
    code = run(["check", files["good"], "-r", files["rules"], "--ref", "stores=%s:id" % ref, "--day", "2024-02-01",
                "--log", str(ref)])
    assert code == 2 and "a --ref file" in capsys.readouterr().err and ref.read_bytes() == before


def test_a_refused_log_writes_no_report_either(files, tmp_path, capsys):
    report = tmp_path / "r.json"
    assert run(["check", files["good"]] + files["common"] + ["--log", str(tmp_path / "v.txt"), "--report", str(report)]) == 2
    assert "must end in .jsonl" in capsys.readouterr().err and not report.exists() and not (tmp_path / "v.txt").exists()


def test_a_refused_report_is_a_line_in_the_log(files, tmp_path, capsys, clock):
    log = tmp_path / "v.jsonl"
    assert run(["check", files["good"]] + files["common"] + ["--log", str(log), "--report", str(tmp_path / "r.txt")]) == 2
    capsys.readouterr()
    (e,) = lines(log)
    assert e["verdict"] == "error" and "--report" in e["error"]


def test_the_log_is_utf_8_with_plain_line_ends_and_keeps_names_as_they_are(files, tmp_path, capsys, clock):
    batch_file = tmp_path / "données.csv"
    batch_file.write_bytes(Path(files["good"]).read_bytes())
    log = tmp_path / "v.jsonl"
    for _ in range(2):
        assert run(["check", str(batch_file)] + files["common"] + ["--log", str(log)]) == 0
    raw = log.read_bytes()
    assert b"\r" not in raw and raw.count(b"\n") == 2 and raw.endswith(b"\n") and not raw.startswith(b"\xef\xbb\xbf")
    assert "données.csv".encode("utf-8") in raw and b"\\u00e9" not in raw


def test_a_line_added_after_half_a_line_is_a_line_of_its_own(files, tmp_path, capsys, clock):
    """A run that was killed may leave half a line: the next check must not be joined to it and lost."""
    log = tmp_path / "v.jsonl"
    log.write_bytes(json.dumps(entry("2024-01-31")).encode("utf-8") + b"\n" + b'{"batchgate": "0.7.0", "at": "2026-12-0')
    assert run(["check", files["bad"]] + files["common"] + ["--log", str(log)]) == 1
    capsys.readouterr()
    raw = log.read_bytes().split(b"\n")
    assert len(raw) == 4 and raw[3] == b"" and raw[1] == b'{"batchgate": "0.7.0", "at": "2026-12-0'
    assert json.loads(raw[2])["verdict"] == "block" and json.loads(raw[0])["day"] == "2024-01-31"
    assert run(["log", str(log)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "v.jsonl: 2 checks: 1 passed, 1 blocked" and "1 line could not be read and was left out" in out


def test_checks_that_end_at_the_same_moment_each_get_their_line(tmp_path):
    """Without a lock lines were lost or cut on Windows (an append there is a seek and then a write), and on Linux an
    empty line was left between two of them."""
    log = tmp_path / "v.jsonl"
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from batchgate.cli import _append_line\n"
            "for i in range(60):\n"
            "    _append_line(sys.argv[2], {'verdict': 'pass', 'who': sys.argv[3], 'i': i, 'pad': 'x' * (50 + (i * 37) % 900)})\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(log), str(w)]) for w in range(6)]
    assert [p.wait(timeout=120) for p in procs] == [0] * 6
    assert b"\n\n" not in log.read_bytes()
    got = lines(log)                                               # every line is whole
    assert sorted((e["who"], e["i"]) for e in got) == sorted((str(w), i) for w in range(6) for i in range(60))


# ================================================================ batchgate log: what the log holds

def entry(day, verdict="pass", breaks=(), at="2026-12-01T06:00:00Z", rules_id="aaaaaaaaaaaaaaaa", reasons=None):
    if reasons is None:
        reasons = ["1 rule(s) clearly broken"] if verdict == "block" else []
    return {"batchgate": "0.7.0", "at": at, "batch": "sales-%s.csv" % day, "rules": "rules.json", "rules_id": rules_id,
            "day": day, "rows": 500, "verdict": verdict, "block": verdict == "block", "reasons": reasons,
            "breaks": [dict(rule=r, rate=0.3, tolerance=0.0, level=lv, source=src, floor=False, rows=150)
                       for r, lv, src in breaks], "drift": {"z": 1.5, "metric": "net.mean"}}


def failed(text="the batch could not be read", at="2026-12-01T06:00:00Z"):
    return {"batchgate": "0.7.0", "at": at, "batch": "sales.csv", "rules": "rules.json", "verdict": "error", "block": None,
            "error": text}


def write_log(path, entries, extra=()):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for e in entries:
            f.write((e if isinstance(e, str) else json.dumps(e)) + "\n")
        for x in extra:
            f.write(x)
    return str(path)


def line_with(out, text):
    found = [x for x in out.splitlines() if text in x]
    assert len(found) == 1, (text, out)
    return found[0]


TAX = "tax = 0 when exempt = 1"
MORE = "2 more rules a little over their history"


def twelve():
    """Twelve checks: 8 passed, 3 blocked, 1 could not run."""
    out = [entry("2024-02-%02d" % d, at="2026-12-%02dT06:00:00Z" % d) for d in range(1, 9)]
    out[2] = entry("2024-02-03", "block", [(SUM, "clear", "rule"), (TAX, "slight", "rule")], at="2026-12-03T06:00:00Z")
    out[4] = entry("2024-02-05", "pass", [(SUM, "note", "rule"), ("columns not in history: extra", "note", "batch"),
                                           (MORE, "note", "rule")], at="2026-12-05T06:00:00Z")
    out[4]["breaks"][2].update(rate=0.0, rows=None)
    out.append(entry("2024-02-09", "block", [(SUM + " (column missing)", "clear", "rule"),
                                              ("rows: 100, fewer than usual (history 450 to 550)", "clear", "row_count")],
                     at="2026-12-09T06:00:00Z"))
    out.append(failed(at="2026-12-10T06:00:00Z"))
    out.append(entry("2024-02-11", "block", [(SUM, "slight", "rule"),
                                              ("rows: 90, fewer than usual (history 450 to 550)", "clear", "row_count")],
                     at="2026-12-11T06:00:00Z", reasons=["1 rule(s) clearly broken", "extreme drift (z 9.1 on rows)"]))
    out.append(entry("2024-02-12", at="2026-12-12T06:00:00Z"))
    return out


def test_log_says_how_many_checks_passed_were_blocked_and_could_not_run(tmp_path, capsys):
    path = write_log(tmp_path / "verdicts.jsonl", twelve())
    assert run(["log", path]) == 0
    said = capsys.readouterr()
    assert said.err == ""
    head = said.out.splitlines()[0]
    assert head == "verdicts.jsonl: 12 checks: 8 passed, 3 blocked, 1 could not run"


def test_log_counts_for_each_rule_the_checks_it_broke_in_and_was_noted_in(tmp_path, capsys):
    path = write_log(tmp_path / "verdicts.jsonl", twelve())
    assert run(["log", path]) == 0
    out = capsys.readouterr().out
    total = line_with(out, SUM)                                    # with and without "(column missing)": one rule
    assert "broken in 3 checks (clear 2, slight 1)" in total and "noted in 1 check" in total
    tax = line_with(out, TAX)
    assert "broken in 1 check (clear 0, slight 1)" in tax and "noted" not in tax
    rows = line_with(out, "[row_count]")                           # a check beside the rules: by its name
    assert "broken in 2 checks (clear 2, slight 0)" in rows and "fewer than usual" not in out
    assert "column missing" not in out
    assert "columns not in history" not in out and MORE not in out             # about the batch, and a count: no rule
    order = [out.index(x) for x in (SUM, "[row_count]", TAX)]
    assert order == sorted(order)                                  # most often broken first


def test_log_lists_the_last_ten_checks_oldest_first(tmp_path, capsys):
    path = write_log(tmp_path / "verdicts.jsonl", twelve())
    assert run(["log", path]) == 0
    out = capsys.readouterr().out
    listed = [x for x in out.splitlines() if re.search(r"\b(PASS|BLOCK|ERROR)\b", x)]
    assert len(listed) == 10
    assert "2024-02-01" not in out and "2024-02-02" not in out     # the two oldest are counted, not listed
    assert [re.search(r"\b(PASS|BLOCK|ERROR)\b", x).group(1) for x in listed] == [
        "BLOCK", "PASS", "PASS", "PASS", "PASS", "PASS", "BLOCK", "ERROR", "BLOCK", "PASS"]
    assert "2026-12-03T06:00:00Z" in listed[0] and "2024-02-03" in listed[0] and "1 rule(s) clearly broken" in listed[0]
    assert "the batch could not be read" in listed[7]
    assert "1 rule(s) clearly broken; extreme drift (z 9.1 on rows)" in listed[8]


def test_log_last_looks_at_the_last_checks_only(tmp_path, capsys):
    path = write_log(tmp_path / "verdicts.jsonl", twelve())
    assert run(["log", path, "--last", "4"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "verdicts.jsonl: the last 4 of 12 checks: 1 passed, 2 blocked, 1 could not run"
    assert "broken in 2 checks (clear 1, slight 1)" in line_with(out, SUM)
    assert TAX not in out
    assert len([x for x in out.splitlines() if re.search(r"\b(PASS|BLOCK|ERROR)\b", x)]) == 4
    assert run(["log", path, "--last", "50"]) == 0                 # more than there are: all of them
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "verdicts.jsonl: 12 checks: 8 passed, 3 blocked, 1 could not run"
    assert len([x for x in out.splitlines() if re.search(r"\b(PASS|BLOCK|ERROR)\b", x)]) == 12
    assert run(["log", path, "--last", "0"]) == 2
    assert "--last" in capsys.readouterr().err


def test_log_of_one_check_and_of_clean_checks(tmp_path, capsys):
    path = write_log(tmp_path / "one.jsonl", [entry("2024-02-01")])
    assert run(["log", path]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "one.jsonl: 1 check: 1 passed, 0 blocked"
    assert "could not run" not in out and "no rule was broken or noted" in out


def test_log_says_when_the_rules_file_changed_between_the_checks(tmp_path, capsys):
    es = [entry("2024-02-01"), entry("2024-02-02", rules_id="bbbbbbbbbbbbbbbb"), entry("2024-02-03", rules_id="bbbbbbbbbbbbbbbb")]
    assert run(["log", write_log(tmp_path / "v.jsonl", es)]) == 0
    assert "2 different rules files" in capsys.readouterr().out
    assert run(["log", write_log(tmp_path / "w.jsonl", es[1:])]) == 0
    assert "different rules files" not in capsys.readouterr().out


def test_log_leaves_out_a_line_it_cannot_read_and_says_so(tmp_path, capsys):
    """A run that was killed may leave half a line; another tool may have written to the file."""
    good = [entry("2024-02-01"), entry("2024-02-02", "block", [(SUM, "clear", "rule")])]
    path = write_log(tmp_path / "v.jsonl", [good[0], "not json at all", "[1, 2]", '{"no": "verdict"}', "", good[1]],
                     extra=['{"batchgate": "0.7.0", "at": "2026-12-0'])
    assert run(["log", path]) == 0
    said = capsys.readouterr()
    assert said.out.splitlines()[0] == "v.jsonl: 2 checks: 1 passed, 1 blocked"
    assert "4 lines could not be read and were left out" in said.out            # the empty line is no line


def test_the_log_can_be_read_while_a_check_holds_it_and_a_check_waits_only_so_long(tmp_path, capsys, monkeypatch):
    log = tmp_path / "v.jsonl"
    C._append_line(str(log), entry("2024-02-01"))
    with open(log, "a+b", buffering=0) as held:
        assert C._lock(held) is True
        try:
            assert run(["log", str(log)]) == 0                     # a reader is never refused
            assert capsys.readouterr().out.splitlines()[0] == "v.jsonl: 1 check: 1 passed, 0 blocked"
            monkeypatch.setattr(C, "LOCK_WAIT", 0.3)
            began = datetime.datetime.now()
            with pytest.raises(OSError, match="another check is writing to it"):
                C._append_line(str(log), entry("2024-02-02"))
            assert datetime.timedelta(seconds=0.25) < datetime.datetime.now() - began < datetime.timedelta(seconds=5)
        finally:
            C._unlock(held)
    C._append_line(str(log), entry("2024-02-02"))                  # the lock is gone with its holder
    assert [e["day"] for e in lines(log)] == ["2024-02-01", "2024-02-02"]


def test_log_reads_a_file_with_a_mark_at_its_start_and_other_line_ends(tmp_path, capsys):
    """An editor on Windows may have saved the file."""
    text = "\r\n".join(json.dumps(e) for e in (entry("2024-02-01"), entry("2024-02-02", "block", [(SUM, "clear", "rule")])))
    (tmp_path / "v.jsonl").write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8") + b"\r\n")
    assert run(["log", str(tmp_path / "v.jsonl")]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "v.jsonl: 2 checks: 1 passed, 1 blocked" and "could not be read" not in out


def test_log_leaves_out_a_line_that_is_not_a_check_whatever_it_holds(tmp_path, capsys):
    odd = [dict(entry("2024-02-01"), breaks="none"), dict(entry("2024-02-01"), breaks=[{"rule": 7, "level": "clear", "source": "rule"}]),
           dict(entry("2024-02-01"), breaks=[{"rule": SUM, "level": "awful", "source": "rule"}]),
           dict(entry("2024-02-01"), verdict="maybe"), dict(entry("2024-02-01"), reasons="none"),
           "[" * 100000 + "]" * 100000, '{"verdict": "pass", "pad": "' + "x" * 200000 + '"']
    path = write_log(tmp_path / "v.jsonl", odd + [entry("2024-02-02")])
    (tmp_path / "v.jsonl").write_bytes((tmp_path / "v.jsonl").read_bytes() + b'{"verdict": "pass", "batch": "\xff\xfe"}\n')
    assert run(["log", path]) == 0
    said = capsys.readouterr()
    assert said.err == "" and said.out.splitlines()[0] == "v.jsonl: 1 check: 1 passed, 0 blocked"
    assert "8 lines could not be read and were left out" in said.out


def test_log_reads_a_line_of_a_later_version_with_more_in_it(tmp_path, capsys):
    e = dict(entry("2024-02-02", "block", [(SUM, "clear", "rule")]), batchgate="0.9.0", new_key={"a": 1})
    e["breaks"][0]["new_key"] = 2
    assert run(["log", write_log(tmp_path / "v.jsonl", [e])]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "v.jsonl: 1 check: 0 passed, 1 blocked" and "broken in 1 check (clear 1, slight 0)" in out


def test_log_counts_a_check_once_per_rule_by_its_worst_level_and_sorts_ties(tmp_path, capsys):
    es = [entry("2024-02-01", "block", [("b rule", "note", "rule"), ("b rule", "slight", "rule"), ("a rule", "clear", "rule"),
                                        ("a rule", "note", "rule"), ("c rule", "clear", "rule"), ("d rule", "note", "rule")]),
          entry("2024-02-02", "pass", [("c rule", "note", "rule"), ("e rule", "note", "rule"), ("d rule", "note", "rule")])]
    assert run(["log", write_log(tmp_path / "v.jsonl", es)]) == 0
    out = capsys.readouterr().out
    for rule, want in (("a rule", "broken in 1 check (clear 1, slight 0)"), ("b rule", "broken in 1 check (clear 0, slight 1)"),
                       ("c rule", "broken in 1 check (clear 1, slight 0), noted in 1 check"), ("d rule", "noted in 2 checks"),
                       ("e rule", "noted in 1 check")):
        assert line_with(out, rule).split(rule, 1)[1].strip() == want, out
    order = [out.index(x) for x in ("c rule", "a rule", "b rule", "d rule", "e rule")]
    assert order == sorted(order)                                  # broken first, then more notes, then by name


def test_log_of_an_empty_file_and_of_no_file(tmp_path, capsys):
    path = write_log(tmp_path / "v.jsonl", [])
    assert run(["log", path]) == 0
    assert capsys.readouterr().out.strip() == "v.jsonl: no checks"
    assert run(["log", str(tmp_path / "none.jsonl")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("batchgate: ") and "none.jsonl" in err and "Traceback" not in err


def test_log_reads_what_check_wrote(files, tmp_path, capsys, clock):
    log = tmp_path / "verdicts.jsonl"
    for name in ("good", "bad", "few", "bad"):
        run(["check", files[name]] + files["common"] + ["--log", str(log)])
    run(["check", str(tmp_path / "gone.csv")] + files["common"] + ["--log", str(log)])
    capsys.readouterr()
    assert run(["log", str(log)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "verdicts.jsonl: 5 checks: 2 passed, 2 blocked, 1 could not run"
    total = line_with(out, SUM)
    assert "broken in 2 checks (clear 2, slight 0)" in total and "noted in 1 check" in total
    assert "different rules files" not in out


def test_help_names_the_log(capsys):
    assert run(["--help"]) == 0
    out = capsys.readouterr().out
    assert "--log verdicts.jsonl" in out and "batchgate log" in out
    assert run(["check", "--help"]) == 0
    assert "--log" in capsys.readouterr().out


# ================================================================ a note for a column of history the batch lacks

def remarked(day, seed, n=2000):
    """Invoices with a remark and a memo on about half the rows, and a time of payment on most: no rule is learned
    about any of the three."""
    d = batch(day, n=n, seed=seed)
    rng = np.random.default_rng(1000 + seed)

    def words():
        w = np.array(["r%d" % i for i in rng.integers(0, 5000, n)], dtype=object)
        w[rng.random(n) < 0.5] = None
        return w
    paid = pd.Series(pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"))
    return d.assign(remark=words(), memo=words(), paid=paid.where(rng.random(n) < 0.7).to_numpy())


def readers(g, column):
    return [r for r in g.rules if column in R.columns(r)]


@pytest.fixture(scope="module")
def remarks():
    g = Gate.fit([(d, remarked(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS)
    for c in ("remark", "memo", "paid"):                           # the case this section is about
        assert c in g.schema and not readers(g, c), [R.describe(r) for r in readers(g, c)]
    return g


def lacking(v):
    return [b for b in v.breaks if b.rule.startswith(LACKING)]


def firm(v):
    return sorted((b.rule, b.level) for b in v.breaks if b.level != "note")


def test_a_batch_without_a_column_no_rule_reads_is_noted(remarks):
    """Until 0.7.0 it passed without a word."""
    d = remarked(DAY, 500)
    assert not lacking(remarks.check(d, DAY, REFS))
    v = remarks.check(d.drop(columns=["remark"]), DAY, REFS)
    (b,) = lacking(v)
    assert b.rule == LACKING + "remark"
    assert b.level == "note" and b.source == "batch" and b.rate == 0.0 and b.tolerance == 0.0 and b.rows is None
    assert "  note   %sremark  [batch]" % LACKING in str(v).splitlines()
    assert json.loads(json.dumps(v.to_dict())) == v.to_dict()


def test_the_note_never_blocks_and_adds_no_break(remarks):
    for seed in range(510, 516):
        d = remarked(DAY, seed)
        whole, cut = remarks.check(d, DAY, REFS), remarks.check(d.drop(columns=["remark", "paid"]), DAY, REFS)
        assert not whole.block and not cut.block and cut.reasons == [], str(cut)
        assert firm(cut) == firm(whole) == []
        assert [b.rule for b in lacking(cut)] == [LACKING + "remark, paid"]


def test_a_column_a_rule_reads_is_reported_by_that_rule_and_not_noted_again(remarks):
    d = remarked(DAY, 502)
    v = remarks.check(d.drop(columns=["tax"]), DAY, REFS)
    assert v.block and [b for b in v.breaks if b.rule == "tax never empty (column missing)" and b.level == "clear"]
    assert not lacking(v)
    both = remarks.check(d.drop(columns=["tax", "remark"]), DAY, REFS)
    assert both.block and both.reasons == v.reasons and firm(both) == firm(v)
    assert [b.rule for b in lacking(both)] == [LACKING + "remark"]


def test_several_missing_columns_are_named_in_one_note_in_the_order_of_history(remarks):
    d = remarked(DAY, 503)
    v = remarks.check(d[[c for c in reversed(d.columns) if c not in ("paid", "memo", "remark")]], DAY, REFS)
    assert [b.rule for b in lacking(v)] == [LACKING + "remark, memo, paid"]


def test_a_rule_about_the_day_that_is_not_checked_without_a_day_leaves_the_column_to_the_note():
    """Without a day the rule "date(invoice_time) = batch day" is not checked, so it reports no missing column."""
    g = Gate.fit([(d, batch(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS)
    g.rules = [r for r in g.rules if "invoice_time" not in R.columns(r) or r["type"] == "batch_day"]
    assert [r["type"] for r in readers(g, "invoice_time")] == ["batch_day"]
    d = batch(DAY, seed=520).drop(columns=["invoice_time"])
    without_day = g.check(d, None, REFS)
    assert not without_day.block and [b.rule for b in lacking(without_day)] == [LACKING + "invoice_time"]
    with_day = g.check(d, DAY, REFS)
    assert with_day.block and not lacking(with_day)
    assert [b.rule for b in with_day.breaks if b.level == "clear"] == ["date(invoice_time) = batch day (column missing)"]


def test_the_note_comes_right_after_the_note_for_a_new_column(remarks):
    d = remarked(DAY, 504).drop(columns=["remark"]).assign(comment="x")
    v = remarks.check(d, DAY, REFS)
    said = [b.rule for b in notes(v, "batch")]
    assert said[:2] == ["columns not in history: comment", LACKING + "remark"]


def test_the_note_keeps_its_place_among_the_other_notes_about_the_batch(remarks):
    d = remarked(DAY, 506, n=3000).drop(columns=["remark"]).assign(comment="x")
    d.loc[5, "net"] = np.inf
    said = [b.rule for b in notes(remarks.check(d, "2024-08-01", REFS), "batch")]
    assert [x.split(":")[0].split(" (")[0] for x in said] == [               # a note with a rate comes first
        "infinite values in net", "columns not in history", "columns of history not in the batch",
        "resend_hash did not run", "more rows than any past batch", "the rules are 184 days old"], said      # 0.8.0: one more


def test_a_rules_file_of_0_3_1_gives_the_note_too():
    from test_060 import COMPAT, COMPAT_DAY, COMPAT_REFS, compat_cases
    g = Gate.load(COMPAT / "rules-0.3.1.json")
    good = compat_cases()["good"]
    g.rules = [r for r in g.rules if "channel" not in R.columns(r)]
    cut = g.check(good.drop(columns=["channel"]), COMPAT_DAY, COMPAT_REFS)
    assert [b.rule for b in lacking(cut)] == [LACKING + "channel"]


def test_a_rules_file_without_a_schema_and_an_empty_batch_get_no_such_note(remarks):
    bare = Gate(remarks.rules, remarks.drift, ref_names=remarks.ref_names, schema=None)
    assert not lacking(bare.check(remarked(DAY, 505).drop(columns=["remark"]), DAY, REFS))
    empty = remarks.check(remarked(DAY, 505).iloc[:0].drop(columns=["remark"]), DAY, REFS)
    assert empty.block and empty.breaks == []


def test_a_rules_file_of_an_earlier_version_gives_the_note_too():
    """A note is no judgment: an older file keeps its verdicts and may say more."""
    from test_060 import COMPAT, COMPAT_DAY, COMPAT_REFS, compat_cases
    g = Gate.load(COMPAT / "rules-0.5.0.json")
    good = compat_cases()["good"]
    free = [c for c in g.schema if not readers(g, c)]
    whole = g.check(good, COMPAT_DAY, COMPAT_REFS)
    assert not whole.block and not lacking(whole)
    if free:                                                       # the stored file has a column no rule reads
        cut = g.check(good.drop(columns=free[:1]), COMPAT_DAY, COMPAT_REFS)
        assert [b.rule for b in lacking(cut)] == [LACKING + free[0]] and firm(cut) == firm(whole)
    else:
        g.rules = [r for r in g.rules if "channel" not in R.columns(r)]
        cut = g.check(good.drop(columns=["channel"]), COMPAT_DAY, COMPAT_REFS)
        assert [b.rule for b in lacking(cut)] == [LACKING + "channel"] and firm(cut) == firm(whole)


def test_audit_counts_no_such_note(remarks):
    later = [(d, remarked(d, 700 + i).drop(columns=["remark"])) for i, d in enumerate(pd.date_range("2024-02-01", periods=5))]
    r = remarks.audit(later, REFS)
    assert r["batches"] == 5 and not any(x["broken"] or x["noted"] for x in r["rules"])


def test_cli_prints_the_note_for_a_missing_column(tmp_path, capsys):
    hist = pd.concat([remarked(d, i, n=400) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))])
    hist.to_csv(tmp_path / "hist.csv", index=False)
    remarked("2024-02-01", 77, n=400).drop(columns=["remark"]).to_csv(tmp_path / "new.csv", index=False)
    assert run(["fit", str(tmp_path / "hist.csv"), "--split-by", "invoice_time", "-o", str(tmp_path / "rules.json")]) == 0
    capsys.readouterr()
    code = run(["check", str(tmp_path / "new.csv"), "-r", str(tmp_path / "rules.json"), "--day", "2024-02-01",
                "--report", str(tmp_path / "r.json"), "--report", str(tmp_path / "r.md"), "--log", str(tmp_path / "v.jsonl")])
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("PASS") and LACKING + "remark" in out
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert [b for b in report["breaks"] if b["rule"] == LACKING + "remark" and b["level"] == "note"]
    assert LACKING + "remark" in (tmp_path / "r.md").read_text(encoding="utf-8")
    assert [b for b in lines(tmp_path / "v.jsonl")[0]["breaks"] if b["rule"] == LACKING + "remark"]


# ================================================================ no warning from pandas 3.1

def from_pandas(caught):
    """The warnings that say pandas will stop doing something."""
    return [str(w.message) for w in caught if issubclass(w.category, (DeprecationWarning, FutureWarning))
            or "quarter" in str(w.message).lower()]


@pytest.mark.parametrize("text, day", [("2014Q2", "2014-04-01"), ("2014-Q2", "2014-04-01"), ("2Q2014", "2014-04-01"),
                                       ("2024q4", "2024-10-01"), ("14Q2", "2014-04-01"), ("2Q14", "2014-04-01"),
                                       ("99Q4", "2099-10-01"), ("4Q-99", "2099-10-01"), ("2024-04", "2024-04-01"), ("April 2024", "2024-04-01"),
                                       ("2024-04-01T10:00:00+05:00", "2024-04-01"), ("20240401", "2024-04-01")])
def test_a_day_is_read_as_before_and_without_a_warning(text, day):
    """pandas 3.1 warns when a quarter is read as a date, and will stop reading it. The day stays what it was."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert as_day(text) == pd.Timestamp(day)
    assert from_pandas(caught) == []


@pytest.mark.parametrize("bad", ["no day at all", "2014Q5", "2014Q0", "Q2", None, float("nan")])
def test_what_is_no_day_is_still_refused(bad):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError):
            as_day(bad)
    assert from_pandas(caught) == []


def test_cli_day_as_a_quarter_gives_no_warning(files, capsys):
    code = run(["check", files["good"], "-r", files["rules"], "--ref", files["ref"], "--day", "2024Q1"])
    said = capsys.readouterr()
    assert code == 1 and "warning" not in said.err.lower(), said.err          # 1 January is not the day of these rows
    assert "date(invoice_time) = batch day" in said.out


def test_history_given_with_quarters_as_days_fits_without_a_warning():
    hist = [("%dQ%d" % (2000 + i // 4, i % 4 + 1), batch(DAY, n=300, seed=i)) for i in range(12)]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        g = Gate.fit(hist, refs=REFS, skip=["batch_day"])
    assert not [m for m in from_pandas(caught) if "quarter" in m.lower()]
    assert g.fitted["first_day"] == "2000-01-01" and g.fitted["last_day"] == "2002-10-01"


# ================================================================ the release

def test_version_and_changelog():
    assert tuple(int(x) for x in batchgate.__version__.split(".")[:2]) >= (0, 7)
    assert ('version = "%s"' % batchgate.__version__) in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## 0.7.0" in log and log.index("## 0.7.0") < log.index("## 0.6.0")


def test_the_readme_gives_the_test_on_unseen_data_with_the_citys_words():
    """The numbers of the one run of 0.7.0 stay, good and bad, with the disclaimer the City asks for. Since 0.8.0
    they are in docs/results.md; the README keeps the main ones, and both pages carry the City's words."""
    readme, results = (" ".join((ROOT / name).read_text(encoding="utf-8").replace("\n> ", " ").split())
                       for name in ("README.md", "docs/results.md"))
    for words in ("2 of 91 clean days (2.2%)", "558 of 720", "77.5%", "30 of 30", "The City of Chicago makes no claims"):
        assert words in readme, words
    for words in ("2 of 91 (2.2%)", "558 of 720 (77.5%)", "693 (67.9%)", "765 (75.0%)", "30 of 30 / 1 of 30",
                  "68 of 90 / 33 of 90", "9 of 30 / 9 of 30", "0 of 61 and 0 of 61", "371 of 480 and 371 of 480",
                  "534 of 696", "660 of 986", "This is one data set.",
                  "This site provides applications using data that has been modified for use from its original source, "
                  "www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no "
                  "claims as to the content, accuracy, timeliness, or completeness of any of the data provided at this "
                  "site. The data provided at this site is subject to change at any time. It is understood that the "
                  "data provided at this site is being used at one’s own risk."):
        assert words in results, words
    assert "has a result on unseen data yet" not in readme and "has a result on unseen data yet" not in results
    entry = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("## 0.7.0")[1].split("## 0.6.0")[0]
    assert "558 of the 720" in entry and "stay experimental" in entry
    assert not re.search(r"\b(first|novel|new method)\b", entry, re.I)


def test_the_examples_pin_the_tag_of_this_version():
    pin = "mkirshad/batchgate@v%s" % batchgate.__version__
    for name in ("README.md", "examples/README.md", "examples/github-workflow.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert pin in text and "@v0.6.0" not in text, name


@pytest.mark.parametrize("version", ["0.6.0", "0.6.0-add"])
def test_a_rules_file_of_0_6_0_saved_again_is_the_same_file(version, tmp_path):
    """Nothing in the file changed with 0.7.0: `batchgate drop` of no rule would write it back as it was."""
    from test_060 import COMPAT
    src = COMPAT / ("rules-%s.json" % version)
    Gate.load(src).save(tmp_path / "again.json")
    assert json.loads((tmp_path / "again.json").read_text(encoding="utf-8")) == json.loads(src.read_text(encoding="utf-8"))


def test_a_fit_of_0_7_0_writes_the_rules_file_format_of_0_6_0(files):
    """Nothing in how a batch is judged changed, so 0.6.0 can still read a file that 0.7.0 wrote."""
    assert json.loads(Path(files["rules"]).read_text(encoding="utf-8"))["format"] == 5


def test_a_whole_batch_gets_no_new_note():
    g = Gate.fit(varied(), refs=REFS)
    for seed in range(600, 606):
        d = batch(DAY, seed=seed)
        if seed % 2:
            d.loc[:400, "tax"] = 0.0
        v = g.check(d, DAY, REFS)
        assert v.block == bool(seed % 2) and not lacking(v)
