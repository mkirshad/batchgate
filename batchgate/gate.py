"""The gate: block a new batch when a rule that held in every past batch breaks; log drift; block on drift only when
it is extreme.

Decision (thresholds fixed in advance, never tuned on the batches being checked):
  block  if any rule breaks clearly        (rate > max(3h, h + 0.01), h = the rule's worst rate in history)
  block  if a rule breaks slightly         (rate > max(1.5h, h + 0.002)) while drift is unusual (z > drift_warn)
  block  if drift alone is extreme         (z > drift_block)
  block  if the batch is empty, or a column the rules read is missing or no longer holds its type
  pass   otherwise; unusual drift alone is reported, not blocked
"""
import json
from dataclasses import dataclass, field

import pandas as pd

from . import rules as R
from .drift import DriftLog

FORMAT = 2


@dataclass
class Break:
    rule: str
    rate: float
    tolerance: float
    level: str              # "clear" or "slight"


@dataclass
class Verdict:
    block: bool
    reasons: list = field(default_factory=list)
    breaks: list = field(default_factory=list)
    drift_z: float = 0.0
    drift_metric: str = ""

    def __str__(self):
        head = "BLOCK" if self.block else "PASS"
        lines = [head + (": " + "; ".join(self.reasons) if self.reasons else "")]
        for b in self.breaks:
            lines.append("  %-6s %s  (%.2f%% of rows, history at most %.2f%%)" % (b.level, b.rule, 100 * b.rate, 100 * b.tolerance))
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
    def __init__(self, rules=None, drift=None, drift_warn=3.0, drift_block=8.0, ref_names=(), schema=None):
        self.rules, self.drift = rules or [], drift
        self.drift_warn, self.drift_block = drift_warn, drift_block
        self.ref_names = list(ref_names)
        self.schema = schema or {}

    # ---- learning ----
    @classmethod
    def fit(cls, history, refs=None, skip=(), kinds=None, **kw):
        """history: list of (day, DataFrame) or of DataFrames, one per past batch, oldest first. At least 5 batches;
        30 or more, covering the seasons you will check, is better.
        refs:  {name: set of valid keys} for reference tables (optional).
        skip:  rule kinds to leave out, from batchgate.rules.KINDS (e.g. skip=["order"]).
        kinds: {column: "numeric" | "code" | "other"} to overrule how a column is read, e.g. a whole-number
               quantity column that should take part in sums: kinds={"qty": "numeric"}.
        drift_block=None blocks on rules only (drift is still reported)."""
        hist = [(h if isinstance(h, tuple) else (None, h)) for h in history]
        if len(hist) < 5:
            raise ValueError("need at least 5 past batches to learn from, got %d" % len(hist))
        bad = [s for s in skip if s not in R.KINDS]
        if bad:
            raise ValueError("unknown rule kind(s) %s; choose from %s" % (bad, ", ".join(R.KINDS)))
        refs = refs or {}
        if all(d is not None for d, _ in hist):
            rules = R.mine(hist, refs, skip, kinds)
        else:
            fake = [(pd.Timestamp("1970-01-01"), df) for _, df in hist]
            rules = R.mine(fake, refs, tuple(skip) + ("batch_day",), kinds)
        return cls(rules, DriftLog.fit(hist), ref_names=refs.keys(),
                   schema={c: _cls(hist[-1][1][c]) for c in hist[-1][1].columns}, **kw)

    def drop(self, *numbers):
        """Remove rules by their number in describe() (1 = first). Returns the removed rules' texts."""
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

    def check(self, df, day=None, refs=None):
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
        z, where = self.drift.score(df) if self.drift else (0.0, "")
        reasons = []
        if any(b.level == "clear" for b in breaks):
            reasons.append("%d rule(s) clearly broken" % sum(b.level == "clear" for b in breaks))
        elif breaks and z > self.drift_warn:
            reasons.append("rule(s) slightly broken while drift is unusual")
        if self.drift_block is not None and z > self.drift_block:
            reasons.append("extreme drift (z %.1f on %s)" % (z, where))
        return Verdict(bool(reasons), reasons, sorted(breaks, key=lambda b: -b.rate), z, where)

    def describe(self):
        return ["%3d  %-60s history at most %.4f" % (i, R.describe(r), r["hist_max"]) for i, r in enumerate(self.rules, 1)]

    # ---- saving: rules are frozen in a file and never re-learned from checked batches ----
    def to_dict(self):
        return dict(format=FORMAT, drift_warn=self.drift_warn, drift_block=self.drift_block, ref_names=self.ref_names,
                    schema=self.schema, rules=[R.to_dict(r) for r in self.rules],
                    drift=self.drift.to_dict() if self.drift else None)

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=1)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("format") not in (1, FORMAT):
            raise ValueError("unknown rules file format")
        return cls(d["rules"], DriftLog.from_dict(d["drift"]) if d["drift"] else None,
                   d["drift_warn"], d["drift_block"], d["ref_names"], d.get("schema"))
