"""What 1.0 promises, held here so that it cannot change by accident (docs/stability.md is the text for people).

A test in this file fails when a promised name, a method's arguments, a command, an option, an exit code, a field of
a report, of a log line or of the bad-rows file, an input of the GitHub Action or a frozen limit changes or goes.
Something new may be added in a minor release: then this file is changed on purpose, in the same commit.

The words of messages, notes and rule texts are not promised and are not held here. What is experimental is listed
apart at the end: it is held too, so that a change to it is made knowingly, but it is outside the promise.
"""
import argparse
import dataclasses
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import batchgate
from batchgate import Break, Gate, Verdict
from batchgate import added as A
from batchgate import cli as C
from batchgate import gate as G
from batchgate import rules as R
from test_060 import run
from test_070 import AT, lines
from test_gate import REFS, STORES, batch

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

# ---- the command line: every command with its options (-h left out)
COMMANDS = {
    "fit": ["--db-env", "--decimal", "--encoding", "--numeric", "--out", "--ref", "--sep", "--skip", "--split-by",
            "--sql", "-o"],
    "check": ["--bad-rows", "--day", "--db-env", "--decimal", "--encoding", "--log", "--previous", "--previous-sql",
              "--ref", "--report", "--rules", "--rules-only", "--sep", "--sql", "-r"],
    "show": ["--values"],
    "drop": ["--value"],
    "log": ["--last"],
    "info": [],
}
POSITIONAL = {"fit": ["files"], "check": ["file"], "show": ["rules"], "drop": ["rules", "numbers"], "log": ["file"],
              "info": ["rules"], "audit": ["rules", "files"]}
# ---- experimental: the option stays, what it takes may change
EXPERIMENTAL_COMMANDS = {"audit": ["--db-env", "--decimal", "--encoding", "--ref", "--sep", "--split-by", "--sql"]}
EXPERIMENTAL_OPTIONS = {"fit": ["--add", "--min-hold"]}

REPORT = ["batchgate", "checked", "verdict", "block", "reasons", "breaks", "drift"]
CHECKED = ["batch", "rules", "day", "rows"]
BREAK = ["rule", "rate", "tolerance", "level", "source", "floor", "rows"]
ERROR_REPORT = ["batchgate", "verdict", "block", "error"]
LOG_LINE = ["batchgate", "at", "batch", "rules", "rules_id", "day", "rows", "verdict", "block", "reasons", "breaks",
            "drift"]
LOG_ERROR = ["batchgate", "at", "batch", "rules", "day", "verdict", "block", "error"]
# an error line has one more field, `reached`, when the verdict was reached before the error (tests/test_080.py)
ACTION_INPUTS = {"file": None, "rules": None, "day": "", "previous": "", "refs": "", "rules-only": "false",
                 "report": "batchgate-report.json", "log": ""}          # None: required, no default


def parsers():
    ap = C._parser()
    return next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction)).choices


def options(p):
    return sorted(s for a in p._actions for s in a.option_strings if s not in ("-h", "--help"))


def positional(p):
    return [a.dest for a in p._actions if not a.option_strings]


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("surface")
    hist = pd.concat([batch(day, n=500, seed=i) for i, day in enumerate(pd.date_range("2024-01-01", periods=12))])
    hist.to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    good = batch("2024-02-01", n=500, seed=99)
    good.to_csv(d / "good.csv", index=False)
    bad = good.copy()
    bad.loc[:150, "tax"] = 0.0
    bad.to_csv(d / "bad.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    assert run(["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "-o", str(d / "rules.json"), "--ref", ref]) == 0
    return {"dir": d, "good": str(d / "good.csv"), "bad": str(d / "bad.csv"), "rules": str(d / "rules.json"),
            "common": ["-r", str(d / "rules.json"), "--ref", ref, "--day", "2024-02-01"]}


# ================================================================ Python

def test_the_package_exports_three_names_and_its_version():
    assert batchgate.__all__ == ["Gate", "Verdict", "Break"]
    assert re.fullmatch(r"\d+\.\d+\.\d+(rc\d+)?", batchgate.__version__)


@pytest.mark.parametrize("name, arguments", [
    ("fit", "(history, refs=None, skip=(), kinds=None, add=(), min_hold=None, *, drift_warn=3.0, drift_block=8.0)"),
    ("check", "(self, df, day=None, refs=None, previous=None)"),
    ("bad_rows", "(self, df, day=None, refs=None, max_rows=10000)"),
    ("drop", "(self, *numbers)"),
    ("drop_value", "(self, column, value)"),
    ("describe", "(self)"),
    ("describe_columns", "(self)"),
    ("save", "(self, path)"),
    ("load", "(path)"),
])
def test_the_methods_of_gate_and_their_arguments(name, arguments):
    assert str(inspect.signature(getattr(Gate, name))) == arguments


def test_fit_takes_the_two_limits_of_the_drift_log_by_name_and_nothing_unnamed():
    hist = [(d, batch(d, n=300, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))]
    g = Gate.fit(hist, refs=REFS, drift_warn=2.5, drift_block=None)
    assert g.drift_warn == 2.5 and g.drift_block is None
    assert (Gate.fit(hist, refs=REFS).drift_warn, Gate.fit(hist, refs=REFS).drift_block) == (3.0, 8.0)
    with pytest.raises(TypeError):
        Gate.fit(hist, refs=REFS, drift_blok=None)                  # a name written wrongly is refused, not swallowed
    with pytest.raises(TypeError):
        Gate.fit(hist, REFS, (), None, (), None, 2.5)               # the limits are given by name only


def test_the_fields_of_a_verdict_and_of_a_break():
    assert [f.name for f in dataclasses.fields(Verdict)] == ["block", "reasons", "breaks", "drift_z", "drift_metric",
                                                             "drift_parts"]
    assert [f.name for f in dataclasses.fields(Break)] == BREAK
    b = Break("a rule", 0.1, 0.0, "clear")
    assert (b.source, b.floor, b.rows) == ("rule", False, None)
    d = Verdict(True, ["1 rule(s) clearly broken"], [b], 2.0, "net.mean", {"base": 2.0}).to_dict()
    assert list(d) == ["verdict", "block", "reasons", "breaks", "drift"] and d["verdict"] == "block"
    assert list(d["breaks"][0]) == BREAK and list(d["drift"]) == ["z", "metric", "parts"]
    assert Verdict(False).to_dict()["verdict"] == "pass"
    json.dumps(d)                                                   # plain values only


def test_a_gate_says_how_it_read_each_column():
    hist = [(d, batch(d, n=300, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))]
    g = Gate.fit(hist, refs=REFS)
    assert isinstance(g.kinds, dict) and set(g.kinds) == set(hist[0][1].columns)
    assert set(g.kinds.values()) <= {"numeric", "code", "other", "time"}
    assert all(isinstance(x, str) for x in g.describe() + g.describe_columns())


def test_the_names_that_skip_and_kinds_take_stay():
    """What `add` takes is experimental and may change; what `skip` and `kinds` take is promised."""
    assert R.KINDS == ("sum", "reference", "domain", "order", "zero_when", "not_null", "batch_day", "unique",
                       "no_duplicate_rows", "determines", "constant")
    assert G.KIND_NAMES == ("numeric", "code", "other")


def test_input_that_cannot_be_used_is_a_value_error():
    hist = [(d, batch(d, n=300, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))]
    for wrong in (lambda: Gate.fit(hist[:3], refs=REFS), lambda: Gate.fit(hist, refs=REFS, skip=["no such kind"]),
                  lambda: Gate.fit(hist, refs=REFS, add=["no such check"]), lambda: Gate.fit("history.csv"),
                  lambda: Gate.fit(hist, refs=REFS).check(hist[0][1], "2024-01-01"),          # the reference table
                  lambda: Gate.fit(hist, refs=REFS).check(hist[0][1], "not a day", REFS),
                  lambda: Gate.fit(hist, refs=REFS).drop(999),
                  lambda: Gate.fit(hist, refs=REFS).drop_value("store", "no such value")):
        with pytest.raises(ValueError):
            wrong()


# ================================================================ the command line

def test_the_commands_and_their_options():
    have = parsers()
    assert sorted(have) == sorted(list(COMMANDS) + list(EXPERIMENTAL_COMMANDS))
    for name, want in COMMANDS.items():
        assert options(have[name]) == sorted(want + EXPERIMENTAL_OPTIONS.get(name, [])), name
    for name, want in POSITIONAL.items():
        assert positional(have[name]) == want, name


def test_python_m_batchgate_is_the_command():
    out = subprocess.run([sys.executable, "-m", "batchgate", "--version"], capture_output=True, text=True, cwd=str(ROOT))
    assert out.returncode == 0 and out.stdout.strip() == "batchgate %s" % batchgate.__version__


def test_the_exit_codes(files, tmp_path, capsys):
    assert run(["check", files["good"]] + files["common"]) == 0                       # pass
    assert run(["check", files["bad"]] + files["common"]) == 1                        # block
    assert run(["check", str(tmp_path / "no-such.csv")] + files["common"]) == 2       # could not run
    assert run(["check", files["good"], "-r", str(tmp_path / "no-rules.json")]) == 2
    assert run(["show", files["rules"]]) == 0 and run(["info"]) == 0
    assert run(["no-such-command"]) == 2
    capsys.readouterr()


# ================================================================ the files it writes

def test_the_fields_of_a_report(files, tmp_path, capsys):
    out = tmp_path / "r.json"
    assert run(["check", files["bad"]] + files["common"] + ["--report", str(out)]) == 1
    r = json.loads(out.read_text(encoding="utf-8"))
    assert list(r) == REPORT and list(r["checked"]) == CHECKED and list(r["drift"]) == ["z", "metric", "parts"]
    assert r["verdict"] == "block" and r["block"] is True and all(list(b) == BREAK for b in r["breaks"])
    assert {b["level"] for b in r["breaks"]} <= {"clear", "slight", "note"}
    assert run(["check", files["good"]] + files["common"] + ["--report", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "pass"
    assert run(["check", str(tmp_path / "no-such.csv")] + files["common"] + ["--report", str(out)]) == 2
    r = json.loads(out.read_text(encoding="utf-8"))
    assert list(r) == ERROR_REPORT and r["verdict"] == "error" and r["block"] is None
    capsys.readouterr()


def test_the_fields_of_a_log_line(files, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(C, "_now", lambda: AT)
    log = tmp_path / "v.jsonl"
    assert run(["check", files["bad"]] + files["common"] + ["--log", str(log)]) == 1
    assert run(["check", str(tmp_path / "no-such.csv")] + files["common"] + ["--log", str(log)]) == 2
    told, failed = lines(log)
    assert list(told) == LOG_LINE and list(told["drift"]) == ["z", "metric"] and told["verdict"] == "block"
    assert all(list(b) == BREAK for b in told["breaks"])
    assert list(failed) == LOG_ERROR and failed["verdict"] == "error" and failed["block"] is None
    assert failed["day"] == "2024-02-01"
    capsys.readouterr()


def test_the_columns_of_the_bad_rows_file(files, tmp_path, capsys):
    out = tmp_path / "bad-rows.csv"
    assert run(["check", files["bad"]] + files["common"] + ["--bad-rows", str(out)]) == 1
    rows = pd.read_csv(out)
    assert list(rows.columns) == ["batchgate_row", "batchgate_rules"] + list(pd.read_csv(files["bad"]).columns)
    assert len(rows) > 100 and rows["batchgate_row"].min() >= 1
    capsys.readouterr()


# ================================================================ the GitHub Action and the package

def action_inputs():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    block = text.split("\ninputs:\n")[1].split("\noutputs:\n")[0]
    out, name = {}, None
    for line in block.splitlines():
        m = re.fullmatch(r"  ([a-z-]+):\s*", line)
        if m:
            name = m.group(1)
            out[name] = {}
        m = re.fullmatch(r"    (required|default):\s*(.*)", line)
        if m:
            out[name][m.group(1)] = m.group(2).strip().strip("\"'")
    return out


def test_the_inputs_of_the_action_their_defaults_and_its_output():
    have = action_inputs()
    assert sorted(have) == sorted(list(ACTION_INPUTS) + ["python-version"])
    for name, default in ACTION_INPUTS.items():
        if default is None:
            assert have[name]["required"] == "true" and "default" not in have[name], name
        else:
            assert have[name]["required"] == "false" and have[name]["default"] == default, name
    assert have["python-version"]["required"] == "false"            # its default is left free
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    outputs = text.split("\noutputs:\n")[1].split("\nruns:\n")[0]
    assert re.findall(r"^  ([a-z-]+):\s*$", outputs, re.M) == ["verdict"]


def test_what_the_package_needs_and_offers():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.10"' in text and '"pandas>=1.5"' in text
    assert re.search(r"^parquet = ", text, re.M) and re.search(r"^sql = ", text, re.M)
    assert 'batchgate = "batchgate.cli:main"' in text


# ================================================================ the limits the verdict promise freezes

def test_the_limits_a_default_verdict_rests_on():
    hist = [(d, batch(d, n=300, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=10))]
    g = Gate.fit(hist, refs=REFS)
    assert (g.drift_warn, g.drift_block) == (3.0, 8.0)             # unusual drift, extreme drift
    assert R.MAX_RATE == 0.02                                       # a rule is kept when it held on 98% of rows
    assert (R.level(0.0101, 0.0), R.level(0.0021, 0.0), R.level(0.002, 0.0)) == ("clear", "slight", None)
    assert (R.level(0.031, 0.01), R.level(0.016, 0.01), R.level(0.015, 0.01)) == ("clear", "slight", None)
    assert A.MIN_ROWS == 20                                         # presence: rows a watched value had on most days
    low = pd.DataFrame({"store": [1] * 9 + [2] * 291})             # presence: under a third of the smallest past share
    held = {"watch": [["store", "1", 0.10]], "always": [], "absent_hist": 0.0}
    assert [x[3] for x in A.check_presence(held, low)] == ["clear"]
    assert [x[3] for x in A.check_presence(held, pd.DataFrame({"store": [1] * 11 + [2] * 289}))] == ["note"]
    assert A.MIN_DUE == 20                                          # and only in a batch where the value is due 20 rows
    held["usual"] = [["store", "1", 0.14]]
    assert [x[3] for x in A.check_presence(held, pd.DataFrame({"store": [2] * 140}))] == ["note"]
    assert [x[3] for x in A.check_presence(held, pd.DataFrame({"store": [2] * 150}))] == ["clear"]
    assert G.FORMAT == 5


# ================================================================ the documents name what is promised

def test_the_reference_names_every_command_option_and_action_input():
    text = (DOCS / "reference.md").read_text(encoding="utf-8")
    for name, p in parsers().items():
        assert "batchgate %s" % name in text, name
        for option in options(p):
            assert option in text, (name, option)
    for name in action_inputs():
        assert "`%s`" % name in text, name
    for name in ("fit", "check", "bad_rows", "drop", "drop_value", "describe", "describe_columns", "save", "load"):
        assert "%s(" % name in text, name
    for field in REPORT + CHECKED + BREAK + LOG_LINE + ["error", "reached", "batchgate_row", "batchgate_rules"]:
        assert "`%s`" % field in text, field


def test_the_stability_document_says_what_is_promised_and_what_is_not():
    text = " ".join((DOCS / "stability.md").read_text(encoding="utf-8").split())
    for word in ("Gate", "Verdict", "Break", "drop_value", "exit code", "experimental", "--add", "--min-hold", "audit",
                 "0.3.1", "Python 3.10", "pandas 1.5", "2.0"):
        assert word in text, word
    for limit in ("z 3", "z 8", "98%", "20 rows", "a third", "due 20 rows"):
        assert limit in text, limit


# ================================================================ experimental: held, but outside the promise

def test_what_is_experimental_today():
    assert A.DEFAULT == ("completeness_all", "presence", "resend_hash")
    assert A.EXPERIMENTAL == ("absent_values", "unit_signature", "row_count")
    assert R.EXPERIMENTAL == ("product", "non_negative", "not_after_day")
    assert str(inspect.signature(Gate.audit)) == "(self, batches, refs=None)"
    have = parsers()
    assert options(have["audit"]) == sorted(EXPERIMENTAL_COMMANDS["audit"])
    for option in EXPERIMENTAL_OPTIONS["fit"]:
        assert option in options(have["fit"])
