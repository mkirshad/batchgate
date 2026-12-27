"""Command line.

  batchgate fit   past1.csv past2.csv ... -o rules.json [--ref NAME=table.csv:COLUMN ...]
  batchgate fit   "past/*.csv" -o rules.json            (the pattern is expanded here, also on Windows)
  batchgate fit   all_history.parquet --split-by DATE_COLUMN -o rules.json [--skip order] [--numeric qty,units]
                  [--add absent_values,unit_signature,row_count,product,non_negative,not_after_day] [--min-hold 0.8]
  batchgate fit   --sql "select ..." --db-env DB_URL --split-by DATE_COLUMN -o rules.json
  batchgate show  rules.json [--values]
  batchgate drop  rules.json 4 7 [--value COLUMN=VALUE ...]
  batchgate check new.csv -r rules.json [--ref NAME=table.csv:COLUMN ...] [--day 2024-04-01] [--rules-only]
                  [--previous yesterday.csv] [--report out.json] [--report out.md] [--bad-rows out.csv]
                  [--log verdicts.jsonl]
  batchgate check --sql "select ..." --db-env DB_URL -r rules.json [--previous-sql "select ..."]
  batchgate log   verdicts.jsonl [--last N]
  batchgate audit rules.json newer1.csv newer2.csv ... [--split-by DATE_COLUMN] [--ref NAME=table.csv:COLUMN ...]
  batchgate info  [rules.json]

CSV files: --sep (";" or "tab"), --decimal (","), --encoding (latin-1); a .tsv file is read with tabs.

`check` exits with 1 when the batch should be blocked, 0 when it passes (so it can stop a pipeline step). Any
command exits with 2 when it could not do its work (a file not found, a wrong option, an unexpected error), so a
pipeline can tell a blocked batch from a check that failed to run. --report writes the verdict to a file (.json or
.md), also when the check could not run. --bad-rows writes the rows that broke a rule to a .csv file: it holds real
rows of the batch.

--log adds one line per check to a .jsonl file: the time, the batch's file name and the verdict, also when the check
could not run. When a report could not be written the line is an error too, and says which verdict was reached. `log`
shows such a file: the last checks, and on how many checks each rule was broken or noted. The log changes no verdict.

`show` lists the rules, numbered, and says how many values the presence check holds; --values lists them. `drop` takes
rules away by their number, and with --value lets one value go (a store that closed); it does all it is asked or nothing.

`audit` (experimental) says which rules break on clean later batches, so that a rule that was only true for a season
can be dropped. It changes nothing.

--sql reads from a database (pip install "batchgate[sql]"). The connection string is read from the environment
variable named by --db-env, and is never printed or written to a report.

batchgate sends nothing anywhere. `info` prints the versions in use and, for a rules file, counts only (no column
names, no values), ready to paste into a bug report.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import platform
import re
import sys
import time
import traceback
import warnings
from collections import Counter

import pandas as pd

from . import added as A
from . import rules as R
from .gate import BAD_ROWS, Gate, _bare, _count, _of_values, as_day, check_row_names, read_days, readable_fitted

ISSUES = "https://github.com/mkirshad/batchgate/issues"
ENDINGS = (".json", ".md")
NO_REPORT = "the report could not be written: %s"
LISTED = 10                                             # checks that `log` lists unless told otherwise
WORDS = {"pass": "PASS", "block": "BLOCK", "error": "ERROR"}      # the verdicts a log line may hold
LEVELS = ("note", "slight", "clear")                    # of a break, the least first
LOCK_WAIT, LOCK_PAUSE = 10.0, 0.005                     # seconds to wait for another check's line; between two tries
LOCK_AT = 1 << 62                                       # Windows: the byte held, far past any log, so reading is never refused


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
            elif _of_values(b["source"], b["floor"]):
                rate += " of values"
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


def _log_path(a):
    """The --log path, refused before anything is read unless it ends in .jsonl and is no file the check reads."""
    if a.log is None:
        return None
    if os.path.splitext(a.log)[1].lower() != ".jsonl":
        raise ValueError("--log %s: the file name must end in .jsonl" % a.log)
    _refuse_same("--log", a.log, _inputs(a))
    return a.log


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
            said = NO_REPORT % e
            if said != text:                             # else it was said already
                print("batchgate: %s" % said, file=sys.stderr)


# ---------------------------------------------------------------- the verdict log

def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _batch_name(a):
    """The batch's file name without its folder, "sql" for a query, None when no batch was named."""
    return "sql" if a.sql else os.path.basename(a.file) if a.file else None


def _one_line(text):
    return " ".join(str(text).split())


def _rules_id(path):
    """Tells one rules file from another: the start of the SHA-256 of its bytes."""
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


def _half_line(f):
    """Whether an open file ends inside a line, as a killed run may leave it."""
    if f.seek(0, os.SEEK_END) == 0:
        return False
    f.seek(-1, os.SEEK_END)
    return f.read(1) != b"\n"


def _try_lock(f):
    """-> True: the log is held for this check. False: another check holds it. None: no lock to be had here (a file
    system without locks), and the line is added without one."""
    if os.name == "nt":
        import msvcrt
        f.seek(LOCK_AT)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError:
        return None
    return True


def _lock(f):
    """Hold the log while a line is added, waiting a little for another check to finish its own. Without it two
    checks that end at the same moment write into each other's line (Windows: an append is a seek and then a write)
    or leave an empty line between them. Reading the log is never held up. -> whether a lock is held"""
    until = time.monotonic() + LOCK_WAIT
    while True:
        got = _try_lock(f)
        if got is not False:
            return bool(got)
        if time.monotonic() >= until:
            raise OSError("another check is writing to it")
        time.sleep(LOCK_PAUSE)


def _unlock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(LOCK_AT)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _append_line(path, entry):
    """One JSON object as one line at the end of the file."""
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    _make_folder(path)
    with open(path, "a+b", buffering=0) as f:            # opened to append: every write goes to the end
        locked = _lock(f)
        try:
            if _half_line(f):
                line = b"\n" + line                     # else this line would be lost with the half one
            left = memoryview(line)
            while left:
                left = left[f.write(left):]
        finally:
            if locked:
                _unlock(f)


def _add_to_log(state, said, rules=None):
    """The check's line in the --log file, never more than one. A log that cannot be written is a warning and changes
    nothing else. rules: the rules file the verdict was made with."""
    from . import __version__
    log, state["log"] = state.get("log"), None
    if log is None:
        return
    path, batch, rules_name = log
    try:
        entry = {"batchgate": __version__, "at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"), "batch": batch,
                 "rules": rules_name}
        if rules is not None:
            entry["rules_id"] = _rules_id(rules)
        _append_line(path, {**entry, **said})
    except Exception as e:
        print("batchgate: the log could not be written: %s" % _one_line(e), file=sys.stderr)


def _log_error(state, text):
    """The line of a check that could not run, or that reached a verdict and could not report it."""
    said = {"day": state.get("day"), "verdict": "error", "block": None, "error": text}
    if "reached" in state:
        said["reached"] = state["reached"]
    _add_to_log(state, said)


def _is_check(e):
    """Whether a line of a log can be shown: another tool may have written to the file."""
    if not isinstance(e, dict) or e.get("verdict") not in tuple(WORDS):
        return False
    reasons, breaks = e.get("reasons", []), e.get("breaks", [])
    return isinstance(reasons, list) and isinstance(breaks, list) and all(
        isinstance(b, dict) and isinstance(b.get("rule"), str) and isinstance(b.get("source"), str)
        and b.get("level") in LEVELS for b in breaks)


def read_log(path):
    """-> (the checks in a log file, oldest first, how many lines could not be read)"""
    checks, unread = [], 0
    with open(path, "rb") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                e = json.loads(line.decode("utf-8-sig"))
            except (ValueError, RecursionError):         # not JSON, not UTF-8, or nested without end
                e = None
            if _is_check(e):
                checks.append(e)
            else:
                unread += 1
    return checks, unread


def _logged_rule(b):
    """What a break counts for in `log`: its rule, a check beside the rules by its name (its text holds numbers that
    differ every day), or None for a note about the batch and for the line that counts small breaks."""
    if b["source"] == "batch" or _bare(b["source"], b.get("rate"), b.get("rows")):
        return None
    return b["rule"].removesuffix(" (column missing)") if b["source"] == "rule" else "[%s]" % b["source"]


def _count_rules(checks):
    """-> [(rule, {level: checks})], most often broken first. A check counts once per rule, by its worst level."""
    counts = {}
    for e in checks:
        worst = {}
        for b in e.get("breaks", []):
            rule = _logged_rule(b)
            if rule is not None:
                worst[rule] = max(worst.get(rule, 0), LEVELS.index(b["level"]))
        for rule, level in worst.items():
            counts.setdefault(rule, Counter())[LEVELS[level]] += 1
    return sorted(counts.items(), key=lambda kv: (-kv[1]["clear"] - kv[1]["slight"], -kv[1]["note"], kv[0]))


def _checks(n):
    return "%d check%s" % (n, "" if n == 1 else "s")


def _rule_lines(counts):
    if not counts:
        return ["no rule was broken or noted"]
    lines, width = ["rules broken or noted:"], min(60, max(len(rule) for rule, _ in counts))
    for rule, n in counts:
        said, broken = [], n["clear"] + n["slight"]
        if broken:
            said.append("broken in %s (clear %d, slight %d)" % (_checks(broken), n["clear"], n["slight"]))
        if n["note"]:
            said.append("noted in %s" % _checks(n["note"]))
        lines.append("  %-*s    %s" % (width, rule, ", ".join(said)))
    return lines


def _check_line(e):
    said = e.get("error", "") if e["verdict"] == "error" else "; ".join(map(str, e.get("reasons", [])))
    return ("  %-20s  %-10s  %-5s  %s" % (e.get("at") or "no time", e.get("day") or "no day", WORDS[e["verdict"]],
                                          _one_line(said))).rstrip()


def describe_log(path, last=None):
    """The lines that `batchgate log` prints. last: look at this many checks only, the last ones."""
    if last is not None and last < 1:
        raise ValueError("--last must be 1 or more, got %d" % last)
    (checks, unread), name = read_log(path), os.path.basename(path)
    of = _checks(len(checks))
    if last is not None and last < len(checks):
        checks, of = checks[-last:], "the last %d of %s" % (last, of)
    if checks:
        n = Counter(e["verdict"] for e in checks)
        lines = ["%s: %s: %d passed, %d blocked%s" % (name, of, n["pass"], n["block"],
                                                      ", %d could not run" % n["error"] if n["error"] else "")]
        listed = checks if last is not None else checks[-LISTED:]
        lines += ["last %s:" % _checks(len(listed))] + [_check_line(e) for e in listed]
        lines += _rule_lines(_count_rules(checks))
        files = {str(e["rules_id"]) for e in checks if e.get("rules_id")}
        if len(files) > 1:
            lines.append("these checks used %d different rules files" % len(files))
    else:
        lines = ["%s: no checks" % name]
    if unread:
        lines.append("1 line could not be read and was left out" if unread == 1 else
                     "%d lines could not be read and were left out" % unread)
    return lines


def _show_warning(message, category, filename, lineno, file=None, line=None):
    print("batchgate: warning: %s" % message, file=sys.stderr)


# ---------------------------------------------------------------- the commands

def main(argv=None):
    """Run the command line. Returns the exit code: 0 pass or done, 1 batch blocked, 2 could not do the work."""
    state = {}
    for stream in (sys.stdout, sys.stderr):              # a value the terminal's encoding cannot show is escaped,
        try:                                             # not an error that costs the verdict (cp1252 on Windows)
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):    # not a text stream of ours to change
            pass
    with warnings.catch_warnings():
        warnings.showwarning = _show_warning
        try:
            return _run(argv, state)
        except (ValueError, OSError) as e:               # a wrong option, too little history, a file not found
            print("batchgate: %s" % e, file=sys.stderr)
            _log_error(state, str(e))
            _error_reports(state, str(e))
            return 2
        except Exception as e:                           # not expected: show it and say where to report it
            traceback.print_exc()
            print("\nbatchgate: this error was not expected and may be a bug. Please report it at %s\n"
                  "with the lines above and the output of `batchgate info` (it shows versions and counts only, "
                  "no column names or values)." % ISSUES, file=sys.stderr)
            text = "%s: %s" % (type(e).__name__, e)
            _log_error(state, text)
            _error_reports(state, text)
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
    c.add_argument("--log", help="add the verdict as one line to this .jsonl file (see `batchgate log`)")
    c.add_argument("--sql", help="read the batch from a database with this query (needs --db-env)")
    c.add_argument("--previous-sql", help="read the batch accepted before this one with this query")
    c.add_argument("--db-env", help="environment variable holding the database connection string")
    _csv_options(c)
    s = sub.add_parser("show", help="list the rules in a rules file, numbered, and what the presence check holds")
    s.add_argument("rules")
    s.add_argument("--values", action="store_true", help="list each value that presence (and absent_values) holds")
    d = sub.add_parser("drop", help="remove rules from a rules file by their number in `show`, or let a value go")
    d.add_argument("rules")
    d.add_argument("numbers", nargs="*", type=int)
    d.add_argument("--value", action="append", metavar="COLUMN=VALUE",
                   help="a value that presence (and absent_values) should no longer hold (may be repeated)")
    v = sub.add_parser("log", help="show a file written by check --log: the last checks, and how often each rule broke")
    v.add_argument("file")
    v.add_argument("--last", type=int, metavar="N", help="look at the last N checks only, and list them all")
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
    if a.cmd == "log":
        print("\n".join(describe_log(a.file, a.last)))
        return 0
    if a.cmd == "fit":
        return _fit(a)
    if a.cmd == "audit":
        return _audit(a)
    if a.cmd == "show":
        g = Gate.load(a.rules)
        print("\n".join(g.describe() + _held_lines(g, a)))
        return 0
    if a.cmd == "drop":
        return _drop(a)
    return _check(a, state)


def _held(g):
    """{check: [(column, value), ...]} for presence and absent_values. A rules file of 0.7.0 keeps the list of
    absent_values under presence."""
    p, out = g.added.get("presence"), {}
    if p is not None:
        out["presence"] = [(c, k) for c, k, _ in p["watch"]]
    always = g.added["absent_values"]["always"] if "absent_values" in g.added else p["always"] if p else []
    if always or "absent_values" in g.added:
        out["absent_values"] = [(c, k) for c, k in always]
    return out


def _in_order(k):
    """Sorts values: numbers by size, then texts."""
    return (0, float(k), k) if re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", k) else (1, 0.0, k)


def _held_lines(g, a):
    """What `show` says of the values that presence and absent_values hold."""
    held, lines = _held(g), []
    said = {"presence": "kept near their past share of rows", "absent_values": "present in every past batch"}
    for check, pairs in held.items():
        lines.append("%s: %s %s%s" % (check, _count(len(pairs), "value"), said[check],
                                      "" if a.values else " (--values lists them)"))
        if a.values:
            for column in dict.fromkeys(c for c, _ in pairs):
                lines.append("  %s: %s" % (column, ", ".join(sorted((k for c, k in pairs if c == column), key=_in_order))))
    if a.values:
        lines.append("to let a value go: batchgate drop %s --value COLUMN=VALUE" % a.rules if held else
                     "no values are held: the rules file has no presence check")
    return lines


def _drop(a):
    """Rules by number and values by name: all of them, or none and the file stays as it is."""
    if not a.numbers and not a.value:
        raise ValueError("say what to drop: the number of a rule, or --value COLUMN=VALUE")
    pairs = [x.partition("=") for x in a.value or []]
    if not all(eq for _, eq, _ in pairs):
        raise ValueError("--value must look like COLUMN=VALUE")
    g = Gate.load(a.rules)
    gone = g.drop(*a.numbers) + [g.drop_value(column, value) for column, _, value in pairs]
    g.save(a.rules)
    for text in gone:
        print("dropped:", text)
    return 0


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
    days = read_days(df[a.split_by])
    # audit keeps whole-number days (20240401) as a nightly file brings them: the check reads them as the rules hold
    # the column, as dates or as numbers
    if not (a.cmd == "audit" and pd.api.types.is_numeric_dtype(df[a.split_by])):
        df[a.split_by] = days
    return [(d, g.reset_index(drop=True)) for d, g in df.groupby(days.dt.normalize())]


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


def _day_text(text):
    """--day as 2024-02-01 for the line of a check that could not run; None when it was not given or is no day."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")              # it is read again, and then warned about, by the check
            return str(as_day(text).date()) if text else None
    except Exception:
        return None


def _write_verdict(paths, r):
    """The reports of a verdict. One that cannot be written stops the check, which then says so."""
    try:
        write_reports(paths, r)
    except (OSError, ValueError) as e:                   # ValueError: text that UTF-8 cannot hold
        raise OSError(NO_REPORT % e) from e


def _check(a, state):
    from . import __version__
    state["day"] = _day_text(a.day)
    log = _log_path(a)                           # refused before the batch is read, and before a report is written
    state["log"] = None if log is None else (log, _batch_name(a), os.path.basename(a.rules))
    state["reports"] = _report_paths(a)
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
    state["reached"] = "block" if v.block else "pass"
    of, said = {"day": None if day is None else str(day.date()), "rows": int(len(df))}, v.to_dict()
    print(v)
    if g.schema and len(df) and not any(c in g.schema for c in df.columns):
        print("batchgate: none of the columns of history are in this batch; if it is a CSV file, is its separator "
              "right? (--sep)", file=sys.stderr)
    r = {"batchgate": __version__,
         "checked": {"batch": _batch_name(a), "rules": os.path.basename(a.rules), **of}}
    r.update(said)
    _write_verdict(state["reports"], r)
    _add_to_log(state, {**of, **said, "drift": {k: said["drift"][k] for k in ("z", "metric")}}, a.rules)
    if bad_rows:
        try:
            print(write_bad_rows(bad_rows, g.bad_rows(df, day, refs, max_rows=None)))
        except Exception as e:                           # the verdict is made and reported: it stands
            print("batchgate: the bad rows could not be written: %s" % e, file=sys.stderr)
    return 1 if v.block else 0


if __name__ == "__main__":
    sys.exit(main())
