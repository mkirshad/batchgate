"""The gate: block a new batch when a rule that held in every past batch breaks; log drift; block on drift only when
it is extreme.

Decision (thresholds fixed in advance, never tuned on the batches being checked):
  block  if any rule breaks clearly        (rate > max(3h, h + 0.01), h = the rule's worst rate in history)
  block  if a rule breaks slightly         (rate > max(1.5h, h + 0.002)) while drift is unusual (z > drift_warn)
  block  if drift alone is extreme         (z > drift_block)
  block  if the batch is empty, or a column the rules read is missing or no longer holds its type
  pass   otherwise; unusual drift alone is reported, not blocked

Checks beside the rules (see batchgate.added) add their own breaks, which count like any rule break, and
completeness_all adds metrics to the drift log. completeness_all and resend_hash are on by default; presence,
unit_signature and row_count are experimental and on only when asked for. Each break says which check raised it
(Break.source).

Three kinds of rule are experimental and learned only when asked for with add=: product (amount = qty x price),
non_negative (price never negative) and not_after_day (no date after the batch's day). See batchgate.rules.

Notes (level "note") are reported and never block: a rule broken a little above its history but under the limit of a
slight break, values a little under their past share (presence), a never-negative rule inside one group, a row count
just outside history (row_count), and about the batch itself (source "batch"): columns history did not have, columns
of history the batch lacks (those no broken rule already names), infinite values, more rows than any past batch, rules
that are old.

Gate.bad_rows lists the rows that broke a rule; Gate.audit says which rules break on clean later batches.

A rules file from an earlier version keeps the verdicts that version gave: what is new in judging applies only when
the file holds it (a drift log of form 2, a rule or check of a new kind).
"""
import datetime
import json
import re
import warnings
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import added as A
from . import rules as R
from .drift import DriftLog

FORMAT = 5          # 5: anything of 0.6.0, so every new fit; 4: a rule of an experimental kind of 0.5.0; 3: checks
                    # beside the rules; 2: rules only
NEW_IN_5 = ("constant", "not_after_day")            # rule kinds that need format 5
KIND_NAMES = ("numeric", "code", "other")          # what kinds= may set
LABELS = (("numeric", "amounts:"), ("code", "codes:"), ("other", "keys:"), ("time", "dates:"))
FEW = 10                                            # fewer past batches than this: fit warns that drift is noisy
MAX_SMALL = 5                                       # small breaks listed per batch; the rest are counted in one note
OLD_AFTER = 90                                      # days after which a note says to fit again
BAD_ROWS = 10000                                    # rows listed by bad_rows unless told otherwise
YEAR = "((?!0000)[0-9]{4}|[0-9]{2})"
QUARTER = re.compile(YEAR + "-?Q([1-4])|([1-4])Q-?" + YEAR, re.IGNORECASE)      # 2014Q2, 2Q2014
ROW, RULES = "batchgate_row", "batchgate_rules"     # the columns bad_rows puts in front
LIST_OF = ("history must be a list of DataFrames or of (day, DataFrame) pairs, one per past batch, oldest first")


@dataclass
class Break:
    rule: str
    rate: float
    tolerance: float
    level: str              # "clear" or "slight" (or "note": reported, never blocks)
    source: str = "rule"    # "rule", "batch" (a note about the batch itself), or the check that raised it
    floor: bool = False     # True when tolerance is a minimum share (presence), not a maximum rate
    rows: int | None = None  # rows of the batch that broke it; None where the break is not about rows


@dataclass
class Verdict:
    block: bool
    reasons: list = field(default_factory=list)
    breaks: list = field(default_factory=list)
    drift_z: float = 0.0
    drift_metric: str = ""
    drift_parts: dict = field(default_factory=dict)

    def __str__(self):
        head = "BLOCK" if self.block else "PASS"
        lines = [head + (": " + "; ".join(self.reasons) if self.reasons else "")]
        for b in self.breaks:
            if b.floor or b.source == "row_count":
                lines.append("  %-6s %s  [%s]" % (b.level, b.rule, b.source))
            elif b.source == "batch" and b.rows is not None:
                lines.append("  %-6s %s  (%s, %.2f%%)  [batch]" % (b.level, b.rule, _count(b.rows, "row"), 100 * b.rate))
            elif b.source == "batch":
                lines.append("  %-6s %s%s  [batch]" % (b.level, b.rule, "  (%.2f%% of rows)" % (100 * b.rate) if b.rate else ""))
            elif b.rows is not None:
                lines.append("  %-6s %s  (%s, %.2f%%; history at most %.2f%%)" % (
                    b.level, b.rule, _count(b.rows, "row"), 100 * b.rate, 100 * b.tolerance))
            elif _bare(b.source, b.rate, b.rows):
                lines.append("  %-6s %s" % (b.level, b.rule))
            else:
                lines.append("  %-6s %s  (%.2f%% of rows, history at most %.2f%%)%s" % (
                    b.level, b.rule, 100 * b.rate, 100 * b.tolerance, "" if b.source == "rule" else "  [%s]" % b.source))
        if self.drift_metric:                            # an empty batch has no drift score
            lines.append("  drift: largest z %.1f on %s" % (self.drift_z, self.drift_metric))
        return "\n".join(lines)

    def to_dict(self):
        """The verdict as plain Python values (json.dumps takes them as they are)."""
        return {"verdict": "block" if self.block else "pass", "block": bool(self.block),
                "reasons": [str(r) for r in self.reasons],
                "breaks": [{"rule": str(b.rule), "rate": float(b.rate), "tolerance": float(b.tolerance),
                            "level": str(b.level), "source": str(b.source), "floor": bool(b.floor),
                            "rows": None if b.rows is None else int(b.rows)} for b in self.breaks],
                "drift": {"z": float(self.drift_z), "metric": str(self.drift_metric),
                          "parts": {str(k): float(v) for k, v in self.drift_parts.items()}}}


def _today():
    return datetime.date.today()


def _count(n, thing):
    """1 row, 2,000 rows."""
    return "{:,} {}{}".format(n, thing, "" if n == 1 else "s")


def _bare(source, rate, rows):
    """A break with no rate and no history of its own: the line that counts the small breaks not listed, or a note
    about the batch such as the age of the rules."""
    return source in ("rule", "batch") and rate == 0 and rows is None


def _cls(s):
    """What a column holds: time, bool, number, text or other."""
    if pd.api.types.is_datetime64_any_dtype(s):
        return "time"
    if pd.api.types.is_bool_dtype(s):
        return "bool"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    return "text" if R.is_text(s) else "other"


def _quarter_start(text):
    """2014Q2 -> 2014-04-01, any other text as it is. Later versions of pandas will not read a quarter as a date."""
    m = QUARTER.fullmatch(text)
    if not m:
        return text
    year, quarter = m.group(1) or m.group(4), int(m.group(2) or m.group(3))
    return "%s-%02d-01" % (year if len(year) == 4 else "20" + year, 3 * quarter - 2)


def as_day(d):
    """A batch's day: the date as written. A time is dropped, and a time zone is dropped without converting. A quarter
    (2014Q2) is its first day."""
    t = pd.Timestamp(_quarter_start(d) if isinstance(d, str) else d)
    if t is pd.NaT:
        raise ValueError("not a day: %r" % (d,))
    if t.tzinfo is not None:
        t = t.tz_localize(None)
    return t.normalize()


def _mixed(s):
    """An object column holding both numbers and text (7 and "A")."""
    if s.dtype != object or pd.api.types.infer_dtype(s, skipna=True) not in ("mixed", "mixed-integer"):
        return False
    t = s.dropna().map(type)
    num = t.map(lambda x: issubclass(x, (int, float, np.integer, np.floating)) and not issubclass(x, (bool, np.bool_)))
    return bool(num.any()) and bool(t.map(lambda x: issubclass(x, str)).any())


def _tidy(df):
    """A past batch made ready to learn from, as a checked batch is: time zones dropped (the time as written is
    kept), decimal.Decimal read as numbers, a column mixing numbers and text read as text. The caller's frame is
    left as it was."""
    out = None
    for c in df.columns:
        s, new = df[c], None
        if pd.api.types.is_datetime64_any_dtype(s) and getattr(s.dt, "tz", None) is not None:
            new = s.dt.tz_localize(None)
        elif s.dtype == object and pd.api.types.infer_dtype(s, skipna=True) == "decimal":
            new = pd.to_numeric(s, errors="coerce")
        elif _mixed(s):
            new = s.map(R.norm_key, na_action="ignore").astype(object)
        if new is not None:
            if out is None:
                out = df.copy()
            out[c] = new
    return df if out is None else out


def _check_names(df, what):
    bad = [c for c in df.columns if not isinstance(c, str)]
    twice = list(dict.fromkeys(df.columns[df.columns.duplicated()]))
    if bad or twice:
        raise ValueError("column names must be text and must not repeat: %s has %s" % (
            what, "; ".join(x for x in ("names that are not text: %s" % ", ".join(map(repr, bad)) if bad else "",
                                        "repeated names: %s" % ", ".join(map(str, twice)) if twice else "") if x)))


def _batches(history, alike=True):
    """-> list of (day or None, DataFrame): checked, empty batches left out (with a warning). alike: refuse batches
    that do not all have the same columns."""
    if isinstance(history, (str, bytes, dict, pd.DataFrame, pd.Series)) or not hasattr(history, "__iter__"):
        raise ValueError(LIST_OF)
    hist = []
    for h in history:
        if isinstance(h, pd.DataFrame):
            hist.append((None, h))
        elif isinstance(h, (tuple, list)) and len(h) == 2 and isinstance(h[1], pd.DataFrame):
            hist.append((None if h[0] is None else as_day(h[0]), h[1]))
        else:
            raise ValueError(LIST_OF)
    empty = [i for i, (_, df) in enumerate(hist, 1) if len(df) == 0]
    if empty:
        warnings.warn("past batch%s %s %s empty and left out" % ("es" if len(empty) > 1 else "", ", ".join(map(str, empty)),
                                                               "are" if len(empty) > 1 else "is"), UserWarning, stacklevel=3)
        hist = [h for i, h in enumerate(hist, 1) if i not in empty]
    for i, (_, df) in enumerate(hist, 1):
        _check_names(df, "past batch %d" % i)
    if hist and alike:
        cols = list(dict.fromkeys(c for _, df in hist for c in df.columns))
        lacking = {c: [i for i, (_, df) in enumerate(hist, 1) if c not in df.columns] for c in cols}
        lacking = {c: v for c, v in lacking.items() if v}
        if lacking:
            raise ValueError("past batches must all have the same columns: " + "; ".join(
                "%s is missing from past batch%s %s" % (c, "es" if len(v) > 1 else "", ", ".join(map(str, v[:10])) + (" ..." if len(v) > 10 else ""))
                for c, v in lacking.items()))
    return hist


def _infinite(hist):
    """The number columns that hold an infinite value in any past batch."""
    return [c for c in hist[0][1].columns if any(
        pd.api.types.is_float_dtype(df[c]) and np.isinf(df[c].to_numpy(dtype="float64", na_value=np.nan)).any()
        for _, df in hist)]


def _fitted(hist, min_hold):
    """When and from what the rules were learned."""
    days = [d for d, _ in hist]
    known = all(d is not None for d in days)
    out = dict(on=_today().isoformat(), batches=len(hist), first_day=str(min(days).date()) if known else None,
               last_day=str(max(days).date()) if known else None)
    if min_hold is not None:
        out["min_hold"] = float(min_hold)
    return out


def _is_date(x):
    """Text of the form YYYY-MM-DD that is a real date."""
    if not isinstance(x, str) or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", x):
        return False
    try:
        return bool(datetime.date.fromisoformat(x))
    except ValueError:
        return False


def readable_fitted(f):
    """Whether a `fitted` block says when and from what the rules were learned (a file may have been edited)."""
    if not isinstance(f, dict) or not _is_date(f.get("on")):
        return False
    n, days = f.get("batches"), [f.get("first_day"), f.get("last_day")]
    return type(n) is int and n >= 1 and (days == [None, None] or all(map(_is_date, days)))


def check_row_names(df):
    """Refuse a batch that has a column named as the ones bad_rows puts in front."""
    taken = [c for c in (ROW, RULES) if c in df.columns]
    if taken:
        raise ValueError("the batch has a column named %s itself: rename it to list the rows that broke a rule"
                         % " and ".join(taken))


def _small_notes(small):
    """The largest few small breaks, and one note that counts the others."""
    small = sorted(small, key=lambda b: -b.rate)
    more = len(small) - MAX_SMALL
    if more > 0:
        small[MAX_SMALL:] = [Break("%d more rule%s a little over their history" % (more, "s" if more > 1 else ""),
                                   0.0, 0.0, "note")]
    return small


class Gate:
    def __init__(self, rules=None, drift=None, drift_warn=3.0, drift_block=8.0, ref_names=(), schema=None, added=None,
                 kinds=None, fitted=None):
        self.rules, self.drift = rules or [], drift
        self.added = added or {}
        self.drift_warn, self.drift_block = drift_warn, drift_block
        self.ref_names = list(ref_names)
        self.schema = schema or {}
        self.kinds = dict(kinds or {})       # how the rule search read each column; {} for a file from before 0.4
        # when and from what it learned; {} for a file from before 0.6, or when it cannot be read
        self.fitted = dict(fitted) if readable_fitted(fitted) else {}

    # ---- learning ----
    @classmethod
    def fit(cls, history, refs=None, skip=(), kinds=None, add=(), min_hold=None, **kw):
        """history: list of (day, DataFrame) or of DataFrames, one per past batch, oldest first. At least 5 batches with
        rows (empty ones are left out, with a warning); 30 or more, covering the seasons you will check, is better.
        A day may carry a time or a time zone: only the date as written counts.
        refs:  {name: set of valid keys} for reference tables (optional).
        skip:  rule kinds to leave out, from batchgate.rules.KINDS (e.g. skip=["order"]), and default checks to
               leave out (skip=["resend_hash", "completeness_all"]).
        kinds: {column: "numeric" | "code" | "other"} to overrule how a column is read, e.g. a whole-number
               quantity column that should take part in sums: kinds={"qty": "numeric"}.
        drift_block=None blocks on rules only (drift is still reported).
        add:   experimental checks to switch on: "presence", "unit_signature", "row_count" (see batchgate.added), and
               experimental rule kinds: "product", "non_negative", "not_after_day" (see batchgate.rules).
        min_hold: experimental: keep a rule that held on at least this share of rows in every past batch, from 0.5 to
               1 (0.98 when not given)."""
        if min_hold is not None and not 0.5 <= min_hold <= 1:
            raise ValueError("min_hold must be between 0.5 and 1 (the share of rows a rule held on), got %s" % min_hold)
        hist = [(d, _tidy(df)) for d, df in _batches(history)]
        if len(hist) < 5:
            raise ValueError("need at least 5 past batches with rows to learn from, got %d" % len(hist))
        if len(hist) < FEW:
            warnings.warn("only %d past batches: drift is noisy with so few and may block clean batches; fit on %d or "
                          "more (30 or more is better)" % (len(hist), FEW), UserWarning, stacklevel=2)
        if kinds:
            cols = list(hist[0][1].columns)
            gone = [c for c in kinds if c not in cols]
            if gone:
                raise ValueError("history has no column %s (named in kinds= or --numeric)" % ", ".join(map(str, gone)))
            wrong = sorted({str(v) for v in kinds.values() if v not in KIND_NAMES})
            if wrong:
                raise ValueError("unknown kind %s in kinds=; choose from %s" % (", ".join(wrong), ", ".join(KIND_NAMES)))
        bad = [s for s in skip if s not in R.KINDS and s not in A.NAMES]
        if bad:
            raise ValueError("unknown rule kind(s) or check(s) %s; choose from %s" % (bad, ", ".join(R.KINDS + A.NAMES)))
        unknown = [a for a in add if a not in A.NAMES and a not in R.EXPERIMENTAL]
        if unknown:
            raise ValueError("unknown check(s) or rule kind(s) %s; choose from %s" % (
                unknown, ", ".join(A.NAMES + R.EXPERIMENTAL)))
        new_kinds = tuple(a for a in R.EXPERIMENTAL if a in add)
        add = [a for a in A.NAMES if (a in A.DEFAULT or a in add) and a not in skip]
        skip = tuple(s for s in skip if s in R.KINDS)
        refs = refs or {}
        inf = _infinite(hist)
        if inf:
            warnings.warn("past batches hold infinite values in %s: they are left out of the drift log" % ", ".join(inf),
                          UserWarning, stacklevel=2)
        k, pool = A.pooled_kinds(hist, kinds)                           # kinds from all of history, not one batch
        as_text = A.text_dates(pool) if "resend_hash" in add else []
        if as_text:
            warnings.warn("resend_hash: %s hold dates as text. A batch re-sent with rewritten dates will not be "
                          "recognised; parse these columns as dates first." % ", ".join(as_text), UserWarning, stacklevel=2)
        with np.errstate(all="ignore"), warnings.catch_warnings():      # numpy has nothing to add on infinite values
            warnings.simplefilter("ignore", RuntimeWarning)
            rules = cls._learn_rules(hist, refs, skip, kinds, new_kinds, min_hold)
            added = cls._learn_checks(hist, add, k, pool)
            drift = DriftLog.fit(hist, all_columns="completeness_all" in add, k=k)
        last = hist[-1][1]
        return cls(rules, drift, ref_names=refs.keys(), schema={c: _cls(last[c]) for c in last.columns}, added=added,
                   kinds={str(c): str(v) for c, v in k.items()}, fitted=_fitted(hist, min_hold), **kw)

    @staticmethod
    def _learn_rules(hist, refs, skip, kinds, new_kinds, min_hold):
        if all(d is not None for d, _ in hist):
            return R.mine(hist, refs, skip, kinds, new_kinds, min_hold)
        undated = [(pd.Timestamp("1970-01-01"), df) for _, df in hist]        # so no rule about the batch's day
        return R.mine(undated, refs, tuple(skip) + ("batch_day",), kinds, tuple(a for a in new_kinds if a not in R.NEEDS_DAY),
                      min_hold)

    @staticmethod
    def _learn_checks(hist, add, k, pool):
        """What the checks beside the rules need to know. k: how each column is read; pool: a sample of history."""
        added = {}
        if "completeness_all" in add:
            added["completeness_all"] = {}
        if "presence" in add:
            added["presence"] = A.fit_presence(hist, [c for c, v in k.items() if v == "code"])
        if "unit_signature" in add:
            nums = [c for c, v in k.items() if v == "numeric"]
            groups = [c for c, v in k.items() if v == "code" and 2 <= pool[c].nunique() <= A.MAX_GROUP_VALUES]
            added["unit_signature"] = A.fit_unit(hist, nums, groups)
        if "resend_hash" in add:
            st = A.fit_resend(hist, [c for c, v in k.items() if v != "time"])
            if st:
                added["resend_hash"] = st
        if "row_count" in add:
            added["row_count"] = A.fit_row_count(hist)
        return added

    def describe_columns(self):
        """How each column was read, one line per kind, and one hint line when whole-number columns were read as codes
        or keys (they then take part in no sum or order rule). [] for a rules file from before 0.4."""
        lines = []
        for kind, label in LABELS:
            cols = [c for c, v in self.kinds.items() if v == kind]
            if cols:
                lines.append("%-8s %s" % (label, ", ".join(cols)))
        whole = [c for c, v in self.kinds.items() if v in ("code", "other") and self.schema.get(c) == "number"]
        if whole:
            lines.append("whole numbers read as codes or keys, not amounts: %s. If some are amounts, fit again with "
                         "kinds={\"name\": \"numeric\"} (command line: --numeric name)" % ", ".join(whole))
        return lines

    def drop(self, *numbers):
        """Remove rules by their number in describe() (1 = first). Returns the removed rules' texts."""
        bad = [n for n in numbers if not 1 <= n <= len(self.rules)]
        if bad:
            raise ValueError("no rule number %s: there are %d rules" % (", ".join(map(str, bad)), len(self.rules)))
        gone = [R.describe(self.rules[n - 1]) for n in numbers]
        self.rules = [r for i, r in enumerate(self.rules, 1) if i not in numbers]
        return gone

    # ---- checking ----
    def _prepare(self, df):
        """Bring the batch's columns to the types they had in history (a CSV gives dates and sometimes numbers as
        text). Values that cannot be read as that type become empty. -> (batch, [(broken type, its rows)])"""
        df, unread = df.copy(), []
        for c, want in self.schema.items():
            if c not in df.columns:
                continue
            s = df[c]
            if isinstance(s.dtype, pd.CategoricalDtype):
                s = df[c] = s.astype(object)
            have, conv = _cls(s), None
            if want == "time" and have != "time":
                conv, what = pd.to_datetime(s, errors="coerce"), "dates"
            elif want == "number" and have != "number":
                conv, what = pd.to_numeric(s, errors="coerce"), "numbers"
            elif want == "text" and (have == "number" or _mixed(s)):
                df[c] = s.map(R.norm_key, na_action="ignore").astype(object)
            if conv is not None:
                lost = (conv.isna() & s.notna()).to_numpy(dtype=bool)
                if lost.any():
                    unread.append(("%s holds %s" % (c, what), lost))
                df[c] = conv
            if want == "time" and getattr(df[c].dt, "tz", None) is not None:
                df[c] = df[c].dt.tz_localize(None)
        return df, unread

    def _need_refs(self, refs):
        missing = [n for n in self.ref_names if n not in refs and any(r.get("ref") == n for r in self.rules)]
        if missing:
            raise ValueError("reference tables needed for checking: %s" % ", ".join(missing))

    def _split_rules(self, df, day):
        """-> (rules that can be checked on this batch, rules with a column missing). Without a day the rules about
        the batch's day are in neither."""
        rules = [r for r in self.rules if day is not None or r["type"] not in R.NEEDS_DAY]
        absent = [any(c not in df.columns for c in R.columns(r)) for r in rules]
        return [r for r, gone in zip(rules, absent) if not gone], [r for r, gone in zip(rules, absent) if gone]

    def _broken(self, df, unread, day, refs):
        """Every type and rule a prepared batch breaks, types first, then in the order of the rules:
        [(text, rate, history, level, rows that broke it)]. Level "small": see batchgate.rules.check."""
        out = []
        for text, lost in unread:
            r = float(lost.mean())
            out.append((text, r, 0.0, R.level(r, 0.0) or "small", lost))
        return out + [(R.describe(i), r, i["hist_max"], lv, bad)
                      for i, r, lv, bad in R.check(self._split_rules(df, day)[0], df, day, refs)]

    def _drift(self, df):
        """-> (largest z, its metric, the drift parts)"""
        with np.errstate(invalid="ignore", over="ignore"):              # infinite values are noted, not warned about
            parts = self.drift.score_parts(df) if self.drift else {}      # one pass over the drift metrics
        z, where = max(parts.values(), key=lambda t: t[0]) if parts else (0.0, "")
        return z, where, parts

    def check(self, df, day=None, refs=None, previous=None):
        """previous: the batch accepted before this one (optional; used by resend_hash)."""
        refs = refs or {}
        self._need_refs(refs)
        _check_names(df, "the batch")
        if previous is not None:
            _check_names(previous, "the previous batch")
        if len(df) == 0:
            return Verdict(True, ["the batch is empty"])
        day = None if day is None else as_day(day)
        df, unread = self._prepare(df)
        absent = self._split_rules(df, day)[1]
        found = [(lv, Break(t, r, h, "note" if lv == "small" else lv, rows=int(bad.sum())))
                 for t, r, h, lv, bad in self._broken(df, unread, day, refs)]
        firm = [[b for lv, b in part if lv != "small"] for part in (found[:len(unread)], found[len(unread):])]
        breaks = firm[0] + self._notes(df, day, absent) + firm[1]        # as 0.5.0 ordered them, for equal rates
        breaks += [Break(R.describe(r) + " (column missing)", 1.0, r["hist_max"], "note" if R.is_note(r) else "clear")
                   for r in absent]
        breaks += self._added_breaks(df, day, previous)
        breaks += _small_notes([b for lv, b in found if lv == "small"])
        z, where, parts = self._drift(df)
        reasons = []
        if any(b.level == "clear" for b in breaks):
            reasons.append("%d rule(s) clearly broken" % sum(b.level == "clear" for b in breaks))
        elif any(b.level == "slight" for b in breaks) and z > self.drift_warn:
            reasons.append("rule(s) slightly broken while drift is unusual")
        if self.drift_block is not None and z > self.drift_block:
            reasons.append("extreme drift (z %.1f on %s)" % (z, where))
        return Verdict(bool(reasons), reasons, sorted(breaks, key=lambda b: (b.level != "clear", -b.rate)), z, where,
                       {n: v[0] for n, v in parts.items()})

    def _added_breaks(self, df, day, previous):
        """What the checks beside the rules say."""
        said = []
        if "presence" in self.added:
            said += [("presence", x) for x in A.check_presence(self.added["presence"], df)]
        if "unit_signature" in self.added:
            said += [("unit_signature", x) for x in A.check_unit(self.added["unit_signature"], df)]
        if "resend_hash" in self.added:
            prev = self._prepare(previous)[0] if previous is not None and len(previous) else None
            said += [("resend_hash", x) for x in A.check_resend(self.added["resend_hash"], df, prev)]
        if "row_count" in self.added:
            said += [("row_count", x) for x in A.check_row_count(self.added["row_count"], len(df), day)]
        return [Break(t, r, h, lv, source, style == "floor") for source, (t, r, h, lv, style) in said]

    def _notes(self, df, day, absent):
        """Said about the batch, never blocking: columns history did not have, columns of history it lacks, infinite
        values, more rows than any past batch, rules that are old. absent: the rules reported as "(column missing)"."""
        out = []
        new = [c for c in df.columns if c not in self.schema] if self.schema else []
        if new:
            out.append(Break("columns not in history: %s" % ", ".join(map(str, new)), 0.0, 0.0, "note", "batch"))
        named = {c for r in absent for c in R.columns(r)}
        lost = [c for c in self.schema if c not in df.columns and c not in named]
        if lost:
            out.append(Break("columns of history not in the batch: %s" % ", ".join(map(str, lost)), 0.0, 0.0, "note",
                             "batch"))
        nums = [c for c in df.columns if pd.api.types.is_float_dtype(df[c])]
        if nums and len(df):
            inf = np.column_stack([np.isinf(df[c].to_numpy(dtype="float64", na_value=np.nan)) for c in nums])
            cols = [c for c, hit in zip(nums, inf.any(axis=0)) if hit]
            if cols:
                hit = inf.any(axis=1)
                out.append(Break("infinite values in %s" % ", ".join(map(str, cols)), float(hit.mean()), 0.0,
                                 "note", "batch", rows=int(hit.sum())))
        most = self.drift.rows_max if self.drift else None               # None for a drift log from before 0.6.0
        if most is not None and len(df) > most and "row_count" not in self.added:      # row_count says it itself
            out.append(Break("more rows than any past batch: {:,} (history at most {:,})".format(len(df), most), 0.0, 0.0,
                             "note", "batch"))
        old = self._old(day)
        return out + ([Break(old, 0.0, 0.0, "note", "batch")] if old else [])

    def _old(self, day):
        """What to say when the rules are old, or None. The batch's day decides; without one, the clock."""
        if not self.fitted:
            return None
        last = self.fitted.get("last_day")
        if day is not None and last:
            days, since = (day.date() - datetime.date.fromisoformat(last)).days, "learned from batches up to %s" % last
        else:
            on = self.fitted["on"]
            days, since = (_today() - datetime.date.fromisoformat(on)).days, "fitted on %s" % on
        if days <= OLD_AFTER:
            return None
        return "the rules are %d days old (%s): fit again on recent history" % (days, since)

    def bad_rows(self, df, day=None, refs=None, max_rows=BAD_ROWS):
        """The rows of a batch that broke a rule or a type named in the verdict of check, in the order of the batch
        and with the values as they were given. Two columns in front: batchgate_row (1 = the batch's first row) and
        batchgate_rules (what that row broke). max_rows: at most this many, the first ones; None for all."""
        if max_rows is not None and (isinstance(max_rows, bool) or not isinstance(max_rows, (int, np.integer)) or max_rows < 0):
            raise ValueError("max_rows must be None or a whole number of 0 or more, got %r" % (max_rows,))
        refs = refs or {}
        self._need_refs(refs)
        _check_names(df, "the batch")
        check_row_names(df)
        found = []
        if len(df):
            day = None if day is None else as_day(day)
            found = [(text, bad) for text, _, _, _, bad in self._broken(*self._prepare(df), day, refs)]
        hit = np.zeros(len(df), dtype=bool)
        for _, bad in found:
            hit |= bad
        at = np.flatnonzero(hit)[:max_rows]
        out = df.iloc[at].copy()
        out.insert(0, ROW, at + 1)
        out.insert(1, RULES, np.array([" | ".join(text for text, bad in found if bad[i]) for i in at], dtype=object))
        return out

    def audit(self, batches, refs=None):
        """Experimental: which rules break on clean later batches, so that a rule that was only true for a season can
        be dropped before it raises a false alarm. batches: as the history of fit, but a batch may lack a column: the
        rules that read it then count as clearly broken. What check only notes is counted as noted, not as broken.
        Reads only: the gate stays as it is."""
        refs = refs or {}
        self._need_refs(refs)
        hist = _batches(batches, alike=False)
        if not hist:
            raise ValueError("no batches with rows to audit the rules on")
        rows = [dict(number=n, rule=R.describe(r), batches=0, broken=0, clear=0, noted=0, worst=0.0,
                     hist_max=float(r["hist_max"])) for n, r in enumerate(self.rules, 1)]
        unusual, extreme, metrics = 0, 0, Counter()
        for day, df in hist:
            df = self._prepare(df)[0]
            for r, row in zip(self.rules, rows):
                if day is None and r["type"] in R.NEEDS_DAY:
                    continue
                gone = any(c not in df.columns for c in R.columns(r))
                rate = 1.0 if gone else R.rate(r, df, day, refs)
                level = "clear" if gone else R.level(rate, r["hist_max"])
                if R.is_note(r):                                     # noted when check notes it, never broken
                    noted, level = level is not None, None
                else:
                    noted = level is None and rate > r["hist_max"]
                row["batches"] += 1
                row["broken"] += level is not None
                row["clear"] += level == "clear"
                row["noted"] += noted
                row["worst"] = max(row["worst"], float(rate))
            z, where, _ = self._drift(df)
            unusual += z > self.drift_warn
            if self.drift_block is not None and z > self.drift_block:
                extreme += 1
                metrics[where] += 1
        return {"batches": len(hist), "rules": rows,
                "drift": {"unusual": int(unusual), "extreme": extreme, "metrics": dict(metrics)}}

    def describe(self):
        return ["%3d  %-60s history at most %.4f" % (i, R.describe(r), r["hist_max"]) for i, r in enumerate(self.rules, 1)]

    # ---- saving: rules are frozen in a file and never re-learned from checked batches ----
    def to_dict(self):
        kinds = {r["type"] for r in self.rules}
        if (self.drift and self.drift.form == 2) or kinds.intersection(NEW_IN_5) or "row_count" in self.added:
            fmt = FORMAT
        else:                                        # a file from an earlier version, saved again: it can still read it
            fmt = 4 if kinds.intersection(R.EXPERIMENTAL) else 3 if self.added else 2
        d = dict(format=fmt, drift_warn=self.drift_warn, drift_block=self.drift_block,
                 ref_names=self.ref_names, schema=self.schema, rules=[R.to_dict(r) for r in self.rules],
                 drift=self.drift.to_dict() if self.drift else None, kinds=self.kinds)
        if self.added:
            d["added"] = R._plain(self.added)
        if self.fitted:
            d["fitted"] = dict(self.fitted)
        return d

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=1)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        fmt = d.get("format")
        if isinstance(fmt, int) and fmt > FORMAT:
            raise ValueError("%s was written by a newer batchgate (rules file format %d; this one reads up to %d): "
                             "upgrade batchgate" % (path, fmt, FORMAT))
        if fmt not in range(1, FORMAT + 1):
            raise ValueError("unknown rules file format")
        return cls(d["rules"], DriftLog.from_dict(d["drift"]) if d["drift"] else None,
                   d["drift_warn"], d["drift_block"], d["ref_names"], d.get("schema"), d.get("added"), d.get("kinds"),
                   d.get("fitted"))
