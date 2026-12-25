"""0.4.0, running in a pipeline: the verdict as data and as a report file, reading from a database, the GitHub
Action and the examples. No check and no verdict changes in 0.4.0."""
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import batchgate
from batchgate import Gate
from batchgate.cli import main
from test_gate import REFS, STORES, batch

ROOT = Path(__file__).resolve().parents[1]
DAY = "2024-02-01"
NEXT = "2024-02-02"
BREAK_KEYS = {"rule", "rate", "tolerance", "level", "source", "floor", "rows"}        # "rows" since 0.6.0


def run(args):
    """The exit code of the command line; a refusal by the argument parser counts as its exit code too."""
    try:
        return main(args)
    except SystemExit as e:
        return e.code


def spoil(df):
    out = df.copy()
    out.loc[:150, "tax"] = 0.0          # total = net + tax + shipping breaks on these rows
    return out


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """History, a good batch, a bad one, the good one sent again a day later, and frozen rules, as files."""
    d = tmp_path_factory.mktemp("pipeline")
    hist = pd.concat([batch(day, n=500, seed=i) for i, day in enumerate(pd.date_range("2024-01-01", periods=12))])
    hist.to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    good = batch(DAY, n=500, seed=99)
    good.to_csv(d / "good.csv", index=False)
    spoil(good).to_csv(d / "bad.csv", index=False)
    again = good.copy()
    again["invoice_time"] += pd.Timedelta(days=1)
    again.to_csv(d / "again.csv", index=False)
    paid = hist.assign(paid_time=hist["invoice_time"] + pd.Timedelta(hours=1))
    paid.to_csv(d / "hist_paid.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    assert main(["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "-o", str(d / "rules.json"), "--ref", ref]) == 0
    return {"dir": d, "ref": ref, "rules": str(d / "rules.json"), "good": str(d / "good.csv"), "bad": str(d / "bad.csv"),
            "again": str(d / "again.csv"), "hist": str(d / "hist.csv"), "hist_paid": str(d / "hist_paid.csv"),
            "frames": {"hist": hist, "good": good, "bad": spoil(good), "again": again, "hist_paid": paid}}


def args_for(files, *more):
    return ["-r", files["rules"], "--ref", files["ref"], "--day", DAY] + list(more)


# ---------------------------------------------------------------- the verdict as data

@pytest.fixture(scope="module")
def gate():
    return Gate.fit([(d, batch(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))], refs=REFS)


def test_verdict_to_dict_of_a_passing_batch(gate):
    v = gate.check(batch("2024-02-10", seed=77), pd.Timestamp("2024-02-10"), REFS)
    d = v.to_dict()
    assert set(d) == {"verdict", "block", "reasons", "breaks", "drift"}
    assert d["verdict"] == "pass" and d["block"] is False and d["reasons"] == []
    assert set(d["drift"]) == {"z", "metric", "parts"}
    assert d["drift"]["z"] == v.drift_z and d["drift"]["metric"] == v.drift_metric
    assert d["drift"]["parts"] == {k: float(x) for k, x in v.drift_parts.items()}
    assert json.loads(json.dumps(d)) == d                     # plain values: json takes them as they are


def test_verdict_to_dict_of_a_blocked_batch(gate):
    df = spoil(batch("2024-02-10", seed=77))
    df.loc[1900:, "store"] = 999                              # a second, smaller break: stores not in the table
    v = gate.check(df, pd.Timestamp("2024-02-10"), REFS)
    d = v.to_dict()
    assert len({b.rule for b in v.breaks}) >= 2               # so the order of the breaks can be seen
    assert v.block and d["verdict"] == "block" and d["block"] is True
    assert d["reasons"] == v.reasons and d["reasons"]
    assert [b["rule"] for b in d["breaks"]] == [b.rule for b in v.breaks] and d["breaks"]   # same order
    for got, b in zip(d["breaks"], v.breaks):
        assert set(got) == BREAK_KEYS
        assert got["rate"] == b.rate and got["tolerance"] == b.tolerance
        assert got["level"] == b.level and got["source"] == b.source
        assert type(got["floor"]) is bool and type(got["rate"]) is float and type(got["tolerance"]) is float
    assert json.loads(json.dumps(d)) == d


def test_verdict_to_dict_names_the_check_that_raised_a_break():
    hist = [(d, batch(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    g = Gate.fit(hist, refs=REFS, add=["presence"])
    df = batch("2024-02-10", seed=77)
    d = g.check(df[df["channel"] != "web"], pd.Timestamp("2024-02-10"), REFS).to_dict()   # one channel is gone
    mine = [b for b in d["breaks"] if b["source"] == "presence"]
    assert mine and any(b["floor"] is True for b in mine)
    assert json.loads(json.dumps(d)) == d


def test_verdict_to_dict_of_an_empty_batch(gate):
    d = gate.check(batch("2024-02-10", seed=77).iloc[:0], pd.Timestamp("2024-02-10"), REFS).to_dict()
    assert d["verdict"] == "block" and d["reasons"] == ["the batch is empty"] and d["breaks"] == []
    assert json.loads(json.dumps(d)) == d


# ---------------------------------------------------------------- check --report

def test_report_json_for_a_passing_batch(files, tmp_path, capsys):
    out = tmp_path / "report.json"
    assert run(["check", files["good"]] + args_for(files, "--report", str(out))) == 0
    assert capsys.readouterr().out.startswith("PASS")                    # what is printed stays
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["batchgate"] == batchgate.__version__
    assert r["checked"] == {"batch": "good.csv", "rules": "rules.json", "day": DAY, "rows": 500}
    assert r["verdict"] == "pass" and r["block"] is False and r["reasons"] == []


def test_report_json_for_a_blocked_batch_is_the_verdict_of_the_python_api(files, tmp_path, capsys):
    out = tmp_path / "report.json"
    assert run(["check", files["bad"]] + args_for(files, "--report", str(out))) == 1
    assert capsys.readouterr().out.startswith("BLOCK")
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r.pop("batchgate") == batchgate.__version__
    assert r.pop("checked") == {"batch": "bad.csv", "rules": "rules.json", "day": DAY, "rows": 500}
    want = Gate.load(files["rules"]).check(pd.read_csv(files["bad"], low_memory=False), pd.Timestamp(DAY), REFS).to_dict()
    assert r == want and r["verdict"] == "block" and r["breaks"]


def test_report_without_a_day_says_so(files, tmp_path):
    out = tmp_path / "report.json"
    assert run(["check", files["good"], "-r", files["rules"], "--ref", files["ref"], "--report", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["checked"]["day"] is None


def test_report_markdown(files, tmp_path):
    md, js = tmp_path / "report.md", tmp_path / "report.json"
    assert run(["check", files["bad"]] + args_for(files, "--report", str(md), "--report", str(js))) == 1   # both
    text = md.read_text(encoding="utf-8")
    r = json.loads(js.read_text(encoding="utf-8"))
    lines = text.splitlines()
    assert lines[0] == "# batchgate: BLOCK"
    for reason in r["reasons"]:
        assert reason in text
    table = [l for l in lines if l.startswith("|")]
    assert len(table) == 2 + len(r["breaks"])                            # a head, a rule, one row for each break
    assert re.fullmatch(r"\|[\s:|-]+\|", table[1])
    for row, b in zip(table[2:], r["breaks"]):
        assert b["level"] in row and b["rule"].replace("|", "\\|") in row
    assert "drift" in text.lower() and r["drift"]["metric"] in text

    ok, okjs = tmp_path / "ok.md", tmp_path / "ok.json"
    assert run(["check", files["good"]] + args_for(files, "--report", str(ok), "--report", str(okjs))) == 0
    lines = ok.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# batchgate: PASS" and not [l for l in lines if l.startswith("|")]
    drift = [l for l in lines if "drift" in l.lower()]                   # no reason names the drift here
    assert drift and json.loads(okjs.read_text(encoding="utf-8"))["drift"]["metric"] in drift[0]


def test_report_makes_missing_folders(files, tmp_path):
    out = tmp_path / "a" / "b" / "report.json"
    assert run(["check", files["good"]] + args_for(files, "--report", str(out))) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "pass"


def test_report_with_another_ending_is_refused_before_the_batch_is_read(files, tmp_path, capsys):
    out = tmp_path / "report.txt"
    assert run(["check", str(tmp_path / "no_such_batch.csv")] + args_for(files, "--report", str(out))) == 2
    err = capsys.readouterr().err
    assert ".json" in err and ".md" in err and "no_such_batch" not in err
    assert not out.exists()


def test_report_is_written_when_the_check_could_not_run(files, tmp_path, capsys, monkeypatch):
    js, md = tmp_path / "e.json", tmp_path / "e.md"
    code = run(["check", str(tmp_path / "no_such_batch.csv")] + args_for(files, "--report", str(js), "--report", str(md)))
    assert code == 2
    r = json.loads(js.read_text(encoding="utf-8"))
    assert set(r) == {"batchgate", "verdict", "block", "error"}
    assert r["verdict"] == "error" and r["block"] is None and r["batchgate"] == batchgate.__version__
    assert isinstance(r["error"], str) and "no_such_batch" in r["error"]
    text = md.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "# batchgate: ERROR" and "no_such_batch" in text

    js2 = tmp_path / "refs.json"                                           # the reference table was not given
    assert run(["check", files["good"], "-r", files["rules"], "--report", str(js2)]) == 2
    assert "reference tables needed" in json.loads(js2.read_text(encoding="utf-8"))["error"]

    def broken(*a, **k):
        raise RuntimeError("something nobody planned for")
    monkeypatch.setattr(Gate, "check", broken)
    js3 = tmp_path / "bug.json"
    assert run(["check", files["good"]] + args_for(files, "--report", str(js3))) == 2
    r = json.loads(js3.read_text(encoding="utf-8"))
    assert r["verdict"] == "error" and "something nobody planned for" in r["error"]
    assert "github.com/mkirshad/batchgate/issues" in capsys.readouterr().err   # still says where to report it


# ---------------------------------------------------------------- reading from a database

ENV = "BATCHGATE_TEST_DB"


@pytest.fixture(scope="module")
def db(files):
    """The same tables as the files, in a SQLite file. Its folder has a name to look for in what is printed."""
    pytest.importorskip("sqlalchemy")
    folder = files["dir"] / "s3cr3t-place"
    folder.mkdir()
    path = folder / "shop.db"
    con = sqlite3.connect(path)
    for name, df in files["frames"].items():
        for c in df.columns[df.dtypes.map(pd.api.types.is_datetime64_any_dtype)]:
            df = df.assign(**{c: df[c].dt.strftime("%Y-%m-%d %H:%M:%S")})          # SQLite keeps dates as text
        df.to_sql(name, con, index=False)
    con.commit()
    con.close()
    return "sqlite:///" + path.as_posix()


def test_fit_and_check_from_a_database(files, db, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(ENV, db)
    rules = str(tmp_path / "sql-rules.json")
    code = run(["fit", "--sql", "select * from hist", "--db-env", ENV, "--split-by", "invoice_time", "-o", rules,
                "--ref", files["ref"]])
    assert code == 0
    assert Gate.load(rules).describe() == Gate.load(files["rules"]).describe()        # the same rules as from the file
    two, two_sql = str(tmp_path / "two.json"), str(tmp_path / "two-sql.json")       # a second date column, text in SQLite
    assert run(["fit", files["hist_paid"], "--split-by", "invoice_time", "-o", two, "--ref", files["ref"]]) == 0
    assert run(["fit", "--sql", "select * from hist_paid", "--db-env", ENV, "--split-by", "invoice_time", "-o", two_sql,
                "--ref", files["ref"]]) == 0
    shown = Gate.load(two).describe()
    assert any("invoice_time <= paid_time" in line for line in shown) and Gate.load(two_sql).describe() == shown
    common = ["--db-env", ENV, "-r", rules, "--ref", files["ref"], "--day", DAY]
    out = tmp_path / "sql.json"
    assert run(["check", "--sql", "select * from good", "--report", str(out)] + common) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["checked"] == {"batch": "sql", "rules": "sql-rules.json",
                                                                       "day": DAY, "rows": 500}
    assert run(["check", "--sql", "select * from bad"] + common) == 1
    assert run(["check", "--sql", "select * from good where store < 0"] + common) == 1       # no rows: an empty batch
    capsys.readouterr()

    again = ["check", "--sql", "select * from again", "--db-env", ENV, "-r", rules, "--ref", files["ref"], "--day", NEXT]
    assert run(again + ["--previous-sql", "select * from good"]) == 1
    assert "already seen in the previous batch" in capsys.readouterr().out
    assert run(["check", "--sql", "select * from again", "--db-env", ENV, "-r", files["rules"], "--ref", files["ref"],
                "--day", NEXT, "--previous", files["good"]]) == 1                              # a file as the previous batch


def test_database_options_that_do_not_fit_are_refused(files, db, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(ENV, db)
    monkeypatch.delenv("BATCHGATE_NOT_SET", raising=False)
    r = ["-r", files["rules"], "--ref", files["ref"]]
    assert run(["check", "--sql", "select * from good", "--db-env", ENV, "--day", DAY] + r) == 0       # this one fits
    assert run(["check", files["good"], "--sql", "select * from good", "--db-env", ENV] + r) == 2     # a file and a query
    assert run(["check"] + r) == 2                                                                   # neither
    assert run(["check", "--sql", "select * from good"] + r) == 2                                    # no --db-env
    assert run(["check", files["good"], "--previous-sql", "select * from good"] + r) == 2            # no --db-env
    assert run(["fit", "--sql", "select * from hist", "--db-env", ENV, "-o", str(tmp_path / "x.json")]) == 2   # no --split-by
    assert run(["fit", files["hist"], "--sql", "select * from hist", "--db-env", ENV, "--split-by", "invoice_time",
                "-o", str(tmp_path / "x.json")]) == 2                                               # files and a query
    assert run(["fit", "-o", str(tmp_path / "x.json")]) == 2                                         # neither
    assert "may be a bug" not in capsys.readouterr().err          # each is refused in words, none is a crash
    assert run(["check", "--sql", "select * from good", "--db-env", "BATCHGATE_NOT_SET"] + r) == 2
    assert "BATCHGATE_NOT_SET" in capsys.readouterr().err
    assert not (tmp_path / "x.json").exists()


def test_decimal_columns_from_a_database_are_read_as_numbers(files, db, tmp_path, capsys, monkeypatch):
    """PostgreSQL and MySQL give NUMERIC columns as decimal.Decimal. Read as they come they would be text keys:
    no sum rule would be learned and no amount watched. They must be read as numbers, like the same file."""
    from decimal import Decimal
    money = ("net", "tax", "shipping", "total")
    sqlite3.register_converter("DECIMAL", lambda b: Decimal(b.decode()))         # used only with detect_types=1
    path = tmp_path / "money.db"
    con = sqlite3.connect(path)
    for name in ("hist", "bad"):
        df = files["frames"][name]
        df = df.assign(invoice_time=df["invoice_time"].dt.strftime("%Y-%m-%d %H:%M:%S"))
        df.to_sql(name, con, index=False, dtype={c: "DECIMAL(12,2)" for c in money})
    con.commit()
    con.close()
    url = "sqlite:///" + path.as_posix() + "?detect_types=1"
    import sqlalchemy
    with sqlalchemy.create_engine(url).connect() as c:                            # the test itself: Decimal does arrive
        assert isinstance(c.execute(sqlalchemy.text("select net from hist")).fetchone()[0], Decimal)
    monkeypatch.setenv(ENV, url)
    rules = str(tmp_path / "money-rules.json")
    assert run(["fit", "--sql", "select * from hist", "--db-env", ENV, "--split-by", "invoice_time", "-o", rules,
                "--ref", files["ref"]]) == 0
    shown = Gate.load(rules).describe()
    assert any("total = net + tax + shipping" in line for line in shown)
    assert shown == Gate.load(files["rules"]).describe()                          # the same rules as from the file
    capsys.readouterr()
    assert run(["check", "--sql", "select * from bad", "--db-env", ENV, "-r", rules, "--ref", files["ref"],
                "--day", DAY]) == 1
    assert "total = net + tax + shipping" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["query", "place", "dialect", "echo"])
def test_the_connection_string_is_never_shown(files, db, tmp_path, capsys, monkeypatch, case):
    url, secret = {"query": (db, "s3cr3t-place"),
                   "place": ("sqlite:///" + (files["dir"] / "s3cr3t-missing" / "x.db").as_posix(), "s3cr3t-missing"),
                   "dialect": ("nosuchdb://someone:pw-s3cr3t@host.invalid/shop", "pw-s3cr3t"),
                   "echo": ("sqlite:///" + (files["dir"] / "s3cr3t-echo" / "x.db").as_posix(), "s3cr3t-echo")}[case]
    monkeypatch.setenv(ENV, url)
    if case == "echo":                                     # a driver that repeats the connection string in its error
        def refuse(given, *a, **k):
            raise RuntimeError("could not connect to %s" % given)
        monkeypatch.setattr(__import__("sqlalchemy"), "create_engine", refuse)
    out = tmp_path / "r.json"
    code = run(["check", "--sql", "select * from no_such_table", "--db-env", ENV, "-r", files["rules"], "--ref",
                files["ref"], "--report", str(out)])
    assert code == 2
    shown = capsys.readouterr()
    report = out.read_text(encoding="utf-8")
    assert json.loads(report)["verdict"] == "error"
    for text in (shown.out, shown.err, report):
        assert secret not in text and url not in text
    assert "may be a bug" not in shown.err                 # a database that says no is not a bug of ours


def test_sql_without_the_extra_says_how_to_install_it(files, tmp_path, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "sqlalchemy", None)                  # as if it were not installed
    monkeypatch.setenv(ENV, "sqlite:///" + (tmp_path / "x.db").as_posix())
    assert run(["check", "--sql", "select 1", "--db-env", ENV, "-r", files["rules"], "--ref", files["ref"]]) == 2
    assert "batchgate[sql]" in capsys.readouterr().err


# ---------------------------------------------------------------- the GitHub Action

def test_action_is_a_composite_action_with_its_inputs():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert re.search(r"using:\s*[\"']?composite", text)
    for name in ("file", "rules", "day", "previous", "refs", "rules-only", "report", "python-version"):
        assert re.search(r"^  %s:\s*$" % re.escape(name), text, re.M), name
    assert re.search(r"^  verdict:\s*$", text, re.M)                       # the output
    assert "github.action_path" in text and "pip install" in text          # installs its own checkout
    assert "--report" in text and "GITHUB_STEP_SUMMARY" in text and "GITHUB_OUTPUT" in text


def test_action_puts_no_input_into_a_shell_script():
    """An input reaches the script through `env:` only: `NAME: ${{ inputs.x }}` on a line of its own. Inside a
    `run:` script a file name with a quote or `$(...)` in it would run as a command."""
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    used = [l for l in text.splitlines() if "inputs." in l and "${{" in l]
    assert used
    for line in used:
        assert re.fullmatch(r"\s+[A-Za-z][A-Za-z0-9_-]*:\s*\$\{\{\s*inputs\.[a-z-]+\s*\}\}\s*", line), line
        assert not line.strip().startswith("run:"), line


def test_action_is_tried_in_ci_on_a_good_and_a_bad_batch():
    text = (ROOT / ".github" / "workflows" / "action.yml").read_text(encoding="utf-8")
    assert len(re.findall(r"uses:\s*\./\s*$", text, re.M)) >= 2          # the good batch and the bad one
    assert not re.search(r"uses:\s*mkirshad/batchgate@", text)             # never a released version
    assert "make_demo_data.py" in text and "good.csv" in text and "bad.csv" in text
    assert "pull_request" in text


# ---------------------------------------------------------------- the examples

EXAMPLES = ROOT / "examples"


def script(name, *args, cwd):
    return subprocess.run([sys.executable, str(EXAMPLES / name), *args], cwd=cwd, capture_output=True, text=True,
                          env={**__import__("os").environ, "PYTHONPATH": str(ROOT)}, timeout=600)


def test_demo_data_is_the_same_every_time(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for folder in (a, b):
        done = script("make_demo_data.py", str(folder), cwd=tmp_path)
        assert done.returncode == 0, done.stderr
    names = sorted(p.name for p in a.iterdir())
    assert names == ["bad.csv", "good.csv", "history.csv", "stores.csv"]
    for name in names:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_example_check_before_load_runs_as_written(tmp_path):
    assert script("make_demo_data.py", cwd=tmp_path).returncode == 0          # no argument: the folder `demo`
    assert (tmp_path / "demo" / "history.csv").exists()
    done = script("check_before_load.py", cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS" in done.stdout and "BLOCK" in done.stdout
    (tmp_path / "demo" / "bad.csv").write_bytes((tmp_path / "demo" / "good.csv").read_bytes())
    assert script("check_before_load.py", cwd=tmp_path).returncode != 0      # the bad batch was not blocked: say so


def test_the_other_examples_are_there():
    dag = (EXAMPLES / "airflow_dag.py").read_text(encoding="utf-8")
    compile(dag, "airflow_dag.py", "exec")                                   # Airflow is not installed here
    assert "batchgate" in dag and "airflow" in dag
    sh = (EXAMPLES / "nightly.sh").read_text(encoding="utf-8")
    assert "batchgate check" in sh and "--report" in sh
    assert re.search(r"uses:\s*mkirshad/batchgate@v", (EXAMPLES / "github-workflow.yml").read_text(encoding="utf-8"))
    readme = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    for name in ("make_demo_data.py", "check_before_load.py", "airflow_dag.py", "nightly.sh", "github-workflow.yml"):
        assert name in readme, name


# ---------------------------------------------------------------- the version and the words

def test_version_and_words():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "%s"' % batchgate.__version__ in project and re.search(r"^sql = \[.*sqlalchemy", project, re.M | re.I)
    assert 'packages = ["batchgate"]' in project                            # the examples stay out of the wheel
    assert "## 0.4.0" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "## In a pipeline" in readme and "--report" in readme and "batchgate[sql]" in readme
    for word in ("first library", "new method that", "used by"):
        assert word not in readme.lower()
