"""The gate: block a new batch when a rule that held in every past batch breaks; log drift; block on drift only when
it is extreme.

Decision (thresholds fixed in advance, never tuned on the batches being checked):
  block  if any rule breaks clearly        (rate > max(3h, h + 0.01), h = the rule's worst rate in history)
  block  if a rule breaks slightly         (rate > max(1.5h, h + 0.002)) while drift is unusual (z > drift_warn)
  block  if drift alone is extreme         (z > drift_block)
  block  if the batch is empty, or a column the rules read is missing or no longer holds its type
  pass   otherwise; unusual drift alone is reported, not blocked

Checks beside the rules (see batchgate.added) add their own breaks, which count like any rule break, and
completeness_all adds metrics to the drift log. completeness_all and resend_hash are on by default; presence and
unit_signature are experimental and on only when asked for. Each break says which check raised it (Break.source).
"""
import json
import warnings
from dataclasses import dataclass, field

import pandas as pd

from . import added as A
from . import rules as R
from .drift import DriftLog

FORMAT = 3


@dataclass
class Break:
    rule: str
    rate: float
    tolerance: float
    level: str              # "clear" or "slight" (or "note": reported, never blocks)
    source: str = "rule"    # "rule", or the check that raised it (batchgate.added.NAMES)
    floor: bool = False     # True when tolerance is a minimum share (presence), not a maximum rate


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
            if b.floor:
                lines.append("  %-6s %s  [%s]" % (b.level, b.rule, b.source))
            else:
                lines.append("  %-6s %s  (%.2f%% of rows, history at most %.2f%%)%s" % (
                    b.level, b.rule, 100 * b.rate, 100 * b.tolerance, "" if b.source == "rule" else "  [%s]" % b.source))
        lines.append("  drift: largest z %.1f on %s" % (self.drift_z, self.drift_metric))
        return "\n".join(lines)


def _cls(s):
    """What a column holds: time, bool, number, text or other."""
    if pd.api.types.is_datetime64_any_dtype(s):
        return "time"
    if pd.api.types.is_bool_dtype(s):
        return "bool"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    return "text" if R.is_text(s) else "other"


class Gate:
    def __init__(self, rules=None, drift=None, drift_warn=3.0, drift_block=8.0, ref_names=(), schema=None, added=None):
        self.rules, self.drift = rules or [], drift
        self.added = added or {}
        self.drift_warn, self.drift_block = drift_warn, drift_block
        self.ref_names = list(ref_names)
        self.schema = schema or {}

    # ---- learning ----
    @classmethod
    def fit(cls, history, refs=None, skip=(), kinds=None, add=(), **kw):
        """history: list of (day, DataFrame) or of DataFrames, one per past batch, oldest first. At least 5 batches;
        30 or more, covering the seasons you will check, is better.
        refs:  {name: set of valid keys} for reference tables (optional).
        skip:  rule kinds to leave out, from batchgate.rules.KINDS (e.g. skip=["order"]), and default checks to
               leave out (skip=["resend_hash", "completeness_all"]).
        kinds: {column: "numeric" | "code" | "other"} to overrule how a column is read, e.g. a whole-number
               quantity column that should take part in sums: kinds={"qty": "numeric"}.
        drift_block=None blocks on rules only (drift is still reported).
        add:   experimental checks to switch on: "presence", "unit_signature" (see batchgate.added)."""
        hist = [(h if isinstance(h, tuple) else (None, h)) for h in history]
        if len(hist) < 5:
            raise ValueError("need at least 5 past batches to learn from, got %d" % len(hist))
        bad = [s for s in skip if s not in R.KINDS and s not in A.NAMES]
        if bad:
            raise ValueError("unknown rule kind(s) or check(s) %s; choose from %s" % (bad, ", ".join(R.KINDS + A.NAMES)))
        unknown = [a for a in add if a not in A.NAMES]
        if unknown:
            raise ValueError("unknown check(s) %s; choose from %s" % (unknown, ", ".join(A.NAMES)))
        add = [a for a in A.NAMES if (a in A.DEFAULT or a in add) and a not in skip]
        skip = tuple(s for s in skip if s in R.KINDS)
        refs = refs or {}
        if all(d is not None for d, _ in hist):
            rules = R.mine(hist, refs, skip, kinds)
        else:
            fake = [(pd.Timestamp("1970-01-01"), df) for _, df in hist]
            rules = R.mine(fake, refs, tuple(skip) + ("batch_day",), kinds)
        last = hist[-1][1]
        added = {}
        k, pool = A.pooled_kinds(hist, kinds)                           # kinds from all of history, not one batch
        if "completeness_all" in add:
            added["completeness_all"] = {}
        if "presence" in add:
            added["presence"] = A.fit_presence(hist, [c for c, v in k.items() if v == "code"])
        if "unit_signature" in add:
            nums = [c for c, v in k.items() if v == "numeric"]
            groups = [c for c, v in k.items() if v == "code" and 2 <= pool[c].nunique() <= A.MAX_GROUP_VALUES]
            added["unit_signature"] = A.fit_unit(hist, nums, groups)
        if "resend_hash" in add:
            as_text = A.text_dates(pool)
            if as_text:
                warnings.warn("resend_hash: %s hold dates as text. A batch re-sent with rewritten dates will not be "
                              "recognised; parse these columns as dates first." % ", ".join(as_text), UserWarning, stacklevel=2)
            st = A.fit_resend(hist, [c for c, v in k.items() if v != "time"])
            if st:
                added["resend_hash"] = st
        return cls(rules, DriftLog.fit(hist, all_columns="completeness_all" in add, k=k), ref_names=refs.keys(),
                   schema={c: _cls(last[c]) for c in last.columns}, added=added, **kw)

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
        text). Values that cannot be read as that type are reported as a broken type and become empty."""
        df, breaks = df.copy(), []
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
            elif want == "text" and have == "number":
                df[c] = s.map(R.norm_key, na_action="ignore").astype(object)
            if conv is not None:
                lost = float((conv.isna() & s.notna()).mean()) if len(s) else 0.0
                lv = R.level(lost, 0.0)
                if lv:
                    breaks.append(Break("%s holds %s" % (c, what), lost, 0.0, lv))
                df[c] = conv
            if want == "time" and getattr(df[c].dt, "tz", None) is not None:
                df[c] = df[c].dt.tz_localize(None)
        return df, breaks

    def check(self, df, day=None, refs=None, previous=None):
        """previous: the batch accepted before this one (optional; used by resend_hash)."""
        refs = refs or {}
        missing = [n for n in self.ref_names if n not in refs and any(r.get("ref") == n for r in self.rules)]
        if missing:
            raise ValueError("reference tables needed for checking: %s" % ", ".join(missing))
        if len(df) == 0:
            return Verdict(True, ["the batch is empty"])
        df, breaks = self._prepare(df)
        rules = [r for r in self.rules if day is not None or r["type"] != "batch_day"]
        absent = [r for r in rules if any(c not in df.columns for c in R.columns(r))]
        present = [r for r in rules if not any(c not in df.columns for c in R.columns(r))]
        breaks += [Break(R.describe(i), rate, i["hist_max"], lvl) for i, rate, lvl in R.check(present, df, day, refs)]
        breaks += [Break(R.describe(r) + " (column missing)", 1.0, r["hist_max"], "clear") for r in absent]
        if "presence" in self.added:
            breaks += [Break(t, r, h, lv, "presence", style == "floor") for t, r, h, lv, style in A.check_presence(self.added["presence"], df)]
        if "unit_signature" in self.added:
            breaks += [Break(t, r, h, lv, "unit_signature") for t, r, h, lv, _ in A.check_unit(self.added["unit_signature"], df)]
        if "resend_hash" in self.added:
            prev = self._prepare(previous)[0] if previous is not None and len(previous) else None
            breaks += [Break(t, r, h, lv, "resend_hash") for t, r, h, lv, _ in A.check_resend(self.added["resend_hash"], df, prev)]
        parts = self.drift.score_parts(df) if self.drift else {}          # one pass over the drift metrics
        z, where = max(parts.values(), key=lambda t: t[0]) if parts else (0.0, "")
        reasons = []
        if any(b.level == "clear" for b in breaks):
            reasons.append("%d rule(s) clearly broken" % sum(b.level == "clear" for b in breaks))
        elif any(b.level == "slight" for b in breaks) and z > self.drift_warn:
            reasons.append("rule(s) slightly broken while drift is unusual")
        if self.drift_block is not None and z > self.drift_block:
            reasons.append("extreme drift (z %.1f on %s)" % (z, where))
        return Verdict(bool(reasons), reasons, sorted(breaks, key=lambda b: (b.level != "clear", -b.rate)), z, where,
                       {n: v[0] for n, v in parts.items()})

    def describe(self):
        return ["%3d  %-60s history at most %.4f" % (i, R.describe(r), r["hist_max"]) for i, r in enumerate(self.rules, 1)]

    # ---- saving: rules are frozen in a file and never re-learned from checked batches ----
    def to_dict(self):
        d = dict(format=FORMAT if self.added else 2, drift_warn=self.drift_warn, drift_block=self.drift_block,
                 ref_names=self.ref_names, schema=self.schema, rules=[R.to_dict(r) for r in self.rules],
                 drift=self.drift.to_dict() if self.drift else None)
        if self.added:
            d["added"] = R._plain(self.added)
        return d

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=1)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("format") not in (1, 2, FORMAT):
            raise ValueError("unknown rules file format")
        return cls(d["rules"], DriftLog.from_dict(d["drift"]) if d["drift"] else None,
                   d["drift_warn"], d["drift_block"], d["ref_names"], d.get("schema"), d.get("added"))
