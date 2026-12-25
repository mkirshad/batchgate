"""Command line.

  batchgate fit   past1.csv past2.csv ... -o rules.json [--ref NAME=table.csv:COLUMN ...]
  batchgate fit   "past/*.csv" -o rules.json            (the pattern is expanded here, also on Windows)
  batchgate fit   all_history.parquet --split-by DATE_COLUMN -o rules.json [--skip order] [--numeric qty,units]
                  [--add presence,unit_signature,row_count,product,non_negative,not_after_day] [--min-hold 0.8]
  batchgate fit   --sql "select ..." --db-env DB_URL --split-by DATE_COLUMN -o rules.json
  batchgate show  rules.json
  batchgate drop  rules.json 4 7
  batchgate check new.csv -r rules.json [--ref NAME=table.csv:COLUMN ...] [--day 2024-04-01] [--rules-only]
                  [--previous yesterday.csv] [--report out.json] [--report out.md] [--bad-rows out.csv]
  batchgate check --sql "select ..." --db-env DB_URL -r rules.json [--previous-sql "select ..."]
  batchgate audit rules.json newer1.csv newer2.csv ... [--split-by DATE_COLUMN] [--ref NAME=table.csv:COLUMN ...]
  batchgate info  [rules.json]

CSV files: --sep (";" or "tab"), --decimal (","), --encoding (latin-1); a .tsv file is read with tabs.

`check` exits with 1 when the batch should be blocked, 0 when it passes (so it can stop a pipeline step). Any
command exits with 2 when it could not do its work (a file not found, a wrong option, an unexpected error), so a
pipeline can tell a blocked batch from a check that failed to run. --report writes the verdict to a file (.json or
.md), also when the check could not run. --bad-rows writes the rows that broke a rule to a .csv file: it holds real
rows of the batch.

`audit` (experimental) says which rules break on clean later batches, so that a rule that was only true for a season
can be dropped. It changes nothing.

--sql reads from a database (pip install "batchgate[sql]"). The connection string is read from the environment
variable named by --db-env, and is never printed or written to a report.

batchgate sends nothing anywhere. `info` prints the versions in use and, for a rules file, counts only (no column
names, no values), ready to paste into a bug report.
"""
import argparse
import glob
import json
import os
import platform
import re
import sys
import traceback
import warnings
from collections import Counter

import pandas as pd

from . import added as A
from . import rules as R
from .gate import BAD_ROWS, Gate, _bare, as_day, check_row_names, readable_fitted

ISSUES = "https://github.com/mkirshad/batchgate/issues"
ENDINGS = (".json", ".md")


def _parse_dates(df):
    """Text columns that plainly hold dates (2024-04-01, 04/01/2024 10:00 ...) become dates."""
    for c in df.columns:
        if not R.is_text(df[c]):
            continue
        s = df[c].dropna().astype(str).head(200)
        if len(s) and (s.str.len() >= 8).all() and s.str.contains(r"\d[-/]\d").all():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")           # pandas warns when it cannot guess one date format
                conv = pd.to_datetime(df[c], errors="coerce")
            if conv.notna().sum() >= 0.95 * df[c].notna().sum():
                df[c] = conv
    return df


def _sep(sep):
    """--sep tab, and \\t as typed, mean a tab."""
    return "\t" if sep in ("tab", "\\t", "\t") else sep


def read(path, dates=True, sep=None, decimal=None, encoding=None):
    """A batch from a file. A file of 0 bytes is an empty batch. sep, decimal, encoding: for CSV files."""
    p = str(path).lower()
    if os.path.isfile(path) and os.path.getsize(path) == 0:
        return pd.DataFrame()
    try:
        if p.endswith(".parquet"):
            try:
                return pd.read_parquet(path)
            except ImportError:
                raise ValueError('%s: reading .parquet files needs pyarrow: pip install "batchgate[parquet]"' % path) from None
        if p.endswith(".json") or p.endswith(".jsonl"):
            df = pd.read_json(path, lines=p.endswith(".jsonl"), encoding=encoding)
        else:
            sep = _sep(sep) if sep else ("\t" if p.endswith(".tsv") else ",")
            if len(sep) == 1:
                df = pd.read_csv(path, low_memory=False, sep=sep, decimal=decimal or ".", encoding=encoding)
            else:                                        # the fast reader takes one character only
                df = pd.read_csv(path, engine="python", sep=re.escape(sep), decimal=decimal or ".", encoding=encoding)
    except UnicodeDecodeError:
        raise ValueError("%s is not %s text: give its encoding, for example --encoding latin-1"
                         % (path, encoding or "UTF-8")) from None
    except (pd.errors.EmptyDataError, pd.errors.ParserError) as e:
        raise ValueError("%s could not be read: %s" % (path, e)) from None
    return _parse_dates(df) if dates else df


def _reader(a):
    return dict(sep=getattr(a, "sep", None), decimal=getattr(a, "decimal", None), encoding=getattr(a, "encoding", None))


def _expand(paths):
    """File names as given; a pattern such as past/*.csv is expanded here (cmd and PowerShell do not), names sorted."""
    out = []
    for p in paths:
        if any(ch in p for ch in "*?[") and not os.path.exists(p):
            found = sorted(glob.glob(p))
            if not found:
                raise ValueError("no file matches %s" % p)
            out += found
        else:
            out.append(p)
    return out


def _scrub(text, url):
    """The error text with the connection string, and each part of it, taken out."""
    parts = [url]
    try:
        from sqlalchemy.engine import make_url
        u = make_url(url)
        parts += [u.render_as_string(hide_password=False), str(u), u.password, u.host, u.username, u.database]
        if u.database:
            parts += [os.path.normpath(u.database), u.database.replace("/", "\\")]
    except Exception:
        pass
    for x in sorted({str(x) for x in parts if x and len(str(x)) >= 3}, key=len, reverse=True):
        text = text.replace(x, "***")
    return text


def query(sql, env):
    """Rows of a query, read with the connection's own execute. env: the environment variable holding the connection
    string, which never appears in what is printed or written."""
    try:
        import sqlalchemy
    except ImportError:
        raise ValueError('--sql needs SQLAlchemy: pip install "batchgate[sql]"') from None
    url = os.environ.get(env)
    if not url:
        raise ValueError("the environment variable %s is not set: it should hold the database connection string" % env)
    try:
        engine = sqlalchemy.create_engine(url)
        try:
            with engine.connect() as con:
                tx = con.begin()
                try:
                    result = con.execute(sqlalchemy.text(sql))
                    cols, rows = list(result.keys()), [tuple(r) for r in result.fetchall()]
                finally:
                    tx.rollback()                        # a query is only read from: nothing it did is kept
        finally:
            engine.dispose()
    except Exception as e:                               # a database that says no is not a bug of batchgate
        raise ValueError("the database did not answer the query: %s" % _scrub("%s: %s" % (type(e).__name__, e), url)) from None
    return pd.DataFrame.from_records(rows, columns=cols, coerce_float=True)   # decimal.Decimal -> numbers


def _ref_parts(spec):
    name, _, rest = spec.partition("=")
    path, _, col = rest.rpartition(":")
    if not (name and path and col):
        raise ValueError("--ref must look like NAME=table.csv:COLUMN")
    return name, path, col


def refs_from(args):
    out = {}
    for name, path, col in map(_ref_parts, args.ref or []):
        table = read(path, dates=False, **_reader(args))
        if col not in table.columns:
            raise ValueError("--ref %s: %s has no column %s" % (name, path, col))
        out[name] = set(table[col].dropna().tolist())
    return out


def info(path=None):
    """Lines for a bug report: versions, and for a rules file counts only (no column names, no values)."""
    from . import __version__
    import numpy
    lines = ["batchgate %s" % __version__,
             "python %s on %s" % (platform.python_version(), platform.platform()),
             "pandas %s, numpy %s" % (pd.__version__, numpy.__version__)]
    try:
        import pyarrow
        lines.append("pyarrow %s" % pyarrow.__version__)
    except ImportError:
        lines.append("pyarrow not installed")
    if path:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        g = Gate.load(path)
        kinds = Counter(r["type"] for r in g.rules)
        lines.append("rules file: format %s, %d rules (%s)" % (
            d.get("format"), len(g.rules), ", ".join("%s %d" % kv for kv in sorted(kinds.items())) or "none"))
        if d.get("fitted") is not None:
            lines.append(_fitted_line(d["fitted"]))
        lines.append("checks stored: %s" % (", ".join(sorted(g.added)) or "none"))
        if g.drift is not None:
            lines.append("drift log: %d metrics on %d columns" % (len(g.drift.mu), len(g.drift.cols) + len(g.drift.extra)))
        if "resend_hash" in g.added:
            lines.append("resend_hash: %d past batches" % len(g.added["resend_hash"]["samples"]))
        lines.append("reference tables: %d; drift_warn %s, drift_block %s" % (len(g.ref_names), g.drift_warn, g.drift_block))
    lines.append("(no column names or data values are shown)")
    return lines


def _fitted_line(f):
    """When and from what the rules were learned: no column names."""
    if not readable_fitted(f):
        return "fitted: unreadable"
    line = "fitted: %s on %s" % (f["on"], _batches(f["batches"]))
    if f.get("first_day") and f.get("last_day"):
        line += ", %s to %s" % (f["first_day"], f["last_day"])
    return line + (", min_hold %s" % f["min_hold"] if "min_hold" in f else "")


# ---------------------------------------------------------------- reports

def markdown(r):
    """A report as Markdown, fit for a GitHub job summary."""
    if r["verdict"] == "error":
        return "# batchgate: ERROR\n\n%s\n" % r["error"]
    lines = ["# batchgate: %s" % r["verdict"].upper(), ""]
    c = r.get("checked")
    if c:
        lines += ["Checked %s against %s%s, %d rows." % (c["batch"], c["rules"], ", day %s" % c["day"] if c["day"] else "",
                                                          c["rows"]), ""]
    if r["reasons"]:
        lines += ["- %s" % x for x in r["reasons"]] + [""]
    if r["breaks"]:
        lines += ["| level | rule | rows | history | check |", "|---|---|---:|---:|---|"]
        for b in r["breaks"]:
            rate, tol = "%.2f%%" % (100 * b["rate"]), ("at least %.2f%%" if b["floor"] else "at most %.2f%%") % (100 * b["tolerance"])
            if _bare(b["source"], b["rate"], b["rows"]):
                rate = tol = ""
            lines.append("| %s | %s | %s | %s | %s |" % (b["level"], b["rule"].replace("|", "\\|"), rate, tol, b["source"]))
        lines.append("")
    if r["drift"]["metric"]:
        lines.append("Drift: largest z %.1f on %s." % (r["drift"]["z"], r["drift"]["metric"]))
    return "\n".join(lines).rstrip() + "\n"


def _same_file(p, q):
    if os.path.exists(p) and os.path.exists(q):
        return os.path.samefile(p, q)
    return os.path.normcase(os.path.realpath(p)) == os.path.normcase(os.path.realpath(q))


def _inputs(a):
    """The files a check reads: [(what it is, path)]. A --ref written wrongly is refused later, by refs_from; until
    then whatever in it may be a file name counts as one."""
    out = [("the batch", a.file), ("the previous batch", a.previous), ("the rules file", a.rules)]
    for spec in a.ref or []:
        try:
            out.append(("a --ref file", _ref_parts(spec)[1]))
        except ValueError:
            rest = spec.partition("=")[2] or spec
            out += [("a --ref file", rest), ("a --ref file", rest.rpartition(":")[0])]
    return [(what, path) for what, path in out if path]


def _refuse_same(option, path, others):
    for what, other in others:
        if _same_file(path, other):
            raise ValueError("%s %s: this is %s, and would be written over" % (option, path, what))


def _report_paths(a):
    """--report paths, refused before anything is read unless each ends in .json or .md and is no file the check reads."""
    for p in a.report or []:
        if os.path.splitext(p)[1].lower() not in ENDINGS:
            raise ValueError("--report %s: the file name must end in .json or .md" % p)
        _refuse_same("--report", p, _inputs(a))
    return list(a.report or [])


def _bad_rows_path(a):
    """The --bad-rows path, refused before anything is read unless it ends in .csv and is no other file of this run."""
    path = a.bad_rows
    if path is None:
        return None
    if os.path.splitext(path)[1].lower() != ".csv":
        raise ValueError("--bad-rows %s: the file name must end in .csv" % path)
    _refuse_same("--bad-rows", path, _inputs(a) + [("a --report file", p) for p in a.report or []])
    return path


def _make_folder(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)


def write_bad_rows(path, rows):
    """The first broken rows as CSV. -> the line to print."""
    _make_folder(path)
    rows.head(BAD_ROWS).to_csv(path, index=False, encoding="utf-8")
    if len(rows) > BAD_ROWS:
        return "the first {:,} of {:,} broken rows written to {}".format(BAD_ROWS, len(rows), path)
    return "%d broken rows written to %s" % (len(rows), path)


def write_reports(paths, r):
    for p in paths:
        _make_folder(p)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            if p.lower().endswith(".json"):
                json.dump(r, f, indent=1, ensure_ascii=False)
                f.write("\n")
            else:
                f.write(markdown(r))


def _error_reports(state, text):
    """When the check could not run, each valid report path still gets a report that says why."""
    from . import __version__
    if state.get("reports"):
        try:
            write_reports(state["reports"], {"batchgate": __version__, "verdict": "error", "block": None, "error": text})
        except Exception as e:                           # the report itself could not be written: say so, go on
            print("batchgate: the report could not be written: %s" % e, file=sys.stderr)


def _show_warning(message, category, filename, lineno, file=None, line=None):
    print("batchgate: warning: %s" % message, file=sys.stderr)


# ---------------------------------------------------------------- the commands

def main(argv=None):
    """Run the command line. Returns the exit code: 0 pass or done, 1 batch blocked, 2 could not do the work."""
    state = {}
    with warnings.catch_warnings():
        warnings.showwarning = _show_warning
        try:
            return _run(argv, state)
        except (ValueError, OSError) as e:               # a wrong option, too little history, a file not found
            print("batchgate: %s" % e, file=sys.stderr)
            _error_reports(state, str(e))
            return 2
        except Exception as e:                           # not expected: show it and say where to report it
            traceback.print_exc()
            print("\nbatchgate: this error was not expected and may be a bug. Please report it at %s\n"
                  "with the lines above and the output of `batchgate info` (it shows versions and counts only, "
                  "no column names or values)." % ISSUES, file=sys.stderr)
            _error_reports(state, "%s: %s" % (type(e).__name__, e))
            return 2


def _csv_options(p):
    p.add_argument("--sep", help='CSV separator, e.g. ";" or "tab" (a .tsv file is read with tabs unasked)')
    p.add_argument("--decimal", help='decimal mark in CSV files, e.g. ","')
    p.add_argument("--encoding", help="text encoding of CSV files, e.g. latin-1 (default UTF-8)")


def _history_options(p):
    """Where past or later batches come from: the same for fit and audit."""
    p.add_argument("--split-by", help="date/time column: one batch per calendar day of it")
    p.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    p.add_argument("--sql", help="read the batches from a database with this query (needs --db-env and --split-by)")
    p.add_argument("--db-env", help="environment variable holding the database connection string")
    _csv_options(p)


def _parser():
    from . import __version__
    ap = argparse.ArgumentParser(prog="batchgate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version="batchgate %s" % __version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit", help="learn rules from past batches and freeze them in a file")
    f.add_argument("files", nargs="*", help="past batches, one file each, or one file with --split-by; patterns allowed")
    f.add_argument("-o", "--out", required=True)
    f.add_argument("--skip", default="", help="rule kinds or default checks to leave out, comma separated: "
                   + ", ".join(R.KINDS + A.DEFAULT))
    f.add_argument("--add", default="", help="experimental checks and rule kinds to switch on, comma separated: "
                   + ", ".join(A.EXPERIMENTAL + R.EXPERIMENTAL))
    f.add_argument("--numeric", default="", help="whole-number columns to treat as amounts (for sums and order rules)")
    f.add_argument("--min-hold", type=float, help="experimental: keep a rule that held on at least this share of rows in "
                   "every past batch, 0.5 to 1 (0.98 when not given)")
    _history_options(f)
    c = sub.add_parser("check", help="check one new batch against frozen rules")
    c.add_argument("file", nargs="?")
    c.add_argument("-r", "--rules", required=True)
    c.add_argument("--day", help="the batch's day, enables the date-equals-batch-day rules (a time is ignored)")
    c.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    c.add_argument("--rules-only", action="store_true", help="never block on drift alone, only on broken rules")
    c.add_argument("--previous", help="the batch accepted before this one: catches the same file delivered again")
    c.add_argument("--report", action="append", help="write the verdict to this file, .json or .md (may be repeated)")
    c.add_argument("--bad-rows", help="write the rows that broke a rule to this .csv file (real rows of the batch)")
    c.add_argument("--sql", help="read the batch from a database with this query (needs --db-env)")
    c.add_argument("--previous-sql", help="read the batch accepted before this one with this query")
    c.add_argument("--db-env", help="environment variable holding the database connection string")
    _csv_options(c)
    s = sub.add_parser("show", help="list the rules in a rules file, numbered")
    s.add_argument("rules")
    d = sub.add_parser("drop", help="remove rules from a rules file by their number in `show`")
    d.add_argument("rules")
    d.add_argument("numbers", nargs="+", type=int)
    u = sub.add_parser("audit", help="experimental: which rules break on clean later batches (changes nothing)")
    u.add_argument("rules")
    u.add_argument("files", nargs="*", help="later batches, one file each, or one file with --split-by; patterns allowed")
    _history_options(u)
    i = sub.add_parser("info", help="versions and, for a rules file, counts only: paste it into a bug report")
    i.add_argument("rules", nargs="?")
    return ap


def _run(argv, state):
    a = _parser().parse_args(argv)

    if a.cmd == "info":
        print("\n".join(info(a.rules)))
        return 0
    if a.cmd == "fit":
        return _fit(a)
    if a.cmd == "audit":
        return _audit(a)
    if a.cmd == "show":
        print("\n".join(Gate.load(a.rules).describe()))
        return 0
    if a.cmd == "drop":
        g = Gate.load(a.rules)
        for text in g.drop(*a.numbers):
            print("dropped:", text)
        g.save(a.rules)
        return 0
    return _check(a, state)


def _read_history(a):
    """The batches fit learns from and audit looks at: files, or a query, one batch per file or per day."""
    if a.sql:
        if a.files:
            raise ValueError("give past batches as files or as --sql, not both")
        if not a.db_env:
            raise ValueError("--sql needs --db-env NAME: the environment variable that holds the connection string")
        if not a.split_by:
            raise ValueError("%s --sql needs --split-by DATE_COLUMN: one batch per day of it" % a.cmd)
        frames = [_parse_dates(query(a.sql, a.db_env))]
    else:
        if not a.files:
            raise ValueError("give past batches as files, or --sql with --db-env")
        frames = [read(p, **_reader(a)) for p in _expand(a.files)]
    if not a.split_by:
        return frames
    df = pd.concat(frames, ignore_index=True)
    if a.split_by not in df.columns:
        raise ValueError("--split-by: the history has no column %s" % a.split_by)
    df[a.split_by] = pd.to_datetime(df[a.split_by])
    return [(d, g.reset_index(drop=True)) for d, g in df.groupby(df[a.split_by].dt.normalize())]


def _fit(a):
    hist = _read_history(a)
    g = Gate.fit(hist, refs_from(a), skip=[x for x in a.skip.split(",") if x],
                 kinds={x: "numeric" for x in a.numeric.split(",") if x}, add=[x for x in a.add.split(",") if x],
                 min_hold=a.min_hold)
    g.save(a.out)
    used = sum(1 for h in hist if len(h[1] if isinstance(h, tuple) else h))      # empty ones were left out
    print("%d rules learned from %d batches -> %s" % (len(g.rules), used, a.out))
    for line in g.describe_columns():
        print(line)
    return 0


def _audit(a):
    g = Gate.load(a.rules)
    r = g.audit(_read_history(a), refs_from(a))
    n = _batches(r["batches"])
    listed = [x for x in r["rules"] if x["broken"] or x["noted"]]
    unchecked = sum(x["batches"] == 0 for x in r["rules"])
    print("audit of %s on %s" % (a.rules, n))
    for x in listed:
        if x["broken"]:
            said = "broken in %d of %s (clear in %d)" % (x["broken"], _batches(x["batches"]), x["clear"])
            said += ", a little over in %d more" % x["noted"] if x["noted"] else ""
        elif R.is_note(g.rules[x["number"] - 1]):        # a note by its kind, however far over
            said = "noted in %d of %s" % (x["noted"], _batches(x["batches"]))
        else:
            said = "a little over its history in %d of %s" % (x["noted"], _batches(x["batches"]))
        print("%4d  %s    %s, worst %.2f%% of rows (history at most %.2f%%)" % (
            x["number"], x["rule"], said, 100 * x["worst"], 100 * x["hist_max"]))
    d = r["drift"]
    print("drift: extreme in %d of %s%s" % (d["extreme"], n, " (%s)" % ", ".join(
        "%s %d" % kv for kv in sorted(d["metrics"].items(), key=lambda kv: -kv[1])) if d["metrics"] else ""))
    if unchecked:
        print("%s not checked: the batches came without a day" % ("1 rule was" if unchecked == 1 else "%d rules were" % unchecked))
    if listed:
        never = sum(x["batches"] > 0 and x["worst"] <= x["hist_max"] for x in r["rules"])
        print("1 rule was never over its history" if never == 1 else "%d rules were never over their history" % never)
        print("to remove a rule: batchgate drop %s NUMBER" % a.rules)
    else:
        print("no rule broke on %s" % n)
    return 0


def _batches(n):
    return "%d batch%s" % (n, "" if n == 1 else "es")


def _check(a, state):
    from . import __version__
    state["reports"] = _report_paths(a)          # refused before the batch is read
    bad_rows = _bad_rows_path(a)
    if (a.file is None) == (a.sql is None):
        raise ValueError("give the batch as a file or as --sql, not both" if a.file else
                         "give the batch to check: a file, or --sql with --db-env")
    if (a.sql or a.previous_sql) and not a.db_env:
        raise ValueError("--sql and --previous-sql need --db-env NAME: the environment variable that holds the "
                         "connection string")
    if a.previous and a.previous_sql:
        raise ValueError("give the previous batch as --previous or as --previous-sql, not both")
    day = as_day(a.day) if a.day else None
    g = Gate.load(a.rules)
    if a.rules_only:
        g.drift_block = None
    refs = refs_from(a)
    df = query(a.sql, a.db_env) if a.sql else read(a.file, dates=False, **_reader(a))
    if bad_rows:
        check_row_names(df)                              # before any verdict is given
    if a.previous_sql:
        previous = query(a.previous_sql, a.db_env)
    elif a.previous:
        previous = read(a.previous, dates=False, **_reader(a))
    else:
        previous = None
    v = g.check(df, day, refs, previous=previous)
    print(v)
    if g.schema and len(df) and not any(c in g.schema for c in df.columns):
        print("batchgate: none of the columns of history are in this batch; if it is a CSV file, is its separator "
              "right? (--sep)", file=sys.stderr)
    r = {"batchgate": __version__,
         "checked": {"batch": "sql" if a.sql else os.path.basename(a.file), "rules": os.path.basename(a.rules),
                     "day": None if day is None else str(day.date()), "rows": int(len(df))}}
    r.update(v.to_dict())
    write_reports(state["reports"], r)
    if bad_rows:
        try:
            print(write_bad_rows(bad_rows, g.bad_rows(df, day, refs, max_rows=None)))
        except Exception as e:                           # the verdict is made and reported: it stands
            print("batchgate: the bad rows could not be written: %s" % e, file=sys.stderr)
    return 1 if v.block else 0


if __name__ == "__main__":
    sys.exit(main())
