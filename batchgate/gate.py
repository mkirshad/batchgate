"""The gate: block a new batch when a rule that held in every past batch breaks; log drift; block on drift only when
it is extreme.

Decision (thresholds fixed in advance, never tuned on the batches being checked):
  block  if any rule breaks clearly        (rate > max(3h, h + 0.01), h = the rule's worst rate in history)
  block  if a rule breaks slightly         (rate > max(1.5h, h + 0.002)) while drift is unusual (z > drift_warn)
  block  if drift alone is extreme         (z > drift_block)
  pass   otherwise; unusual drift alone is reported, not blocked
"""
import json
from dataclasses import dataclass, field

import pandas as pd

from . import rules as R
from .drift import DriftLog

FORMAT = 1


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


class Gate:
    def __init__(self, rules=None, drift=None, drift_warn=3.0, drift_block=8.0, ref_names=()):
        self.rules, self.drift = rules or [], drift
        self.drift_warn, self.drift_block = drift_warn, drift_block
        self.ref_names = list(ref_names)

    # ---- learning ----
    @classmethod
    def fit(cls, history, refs=None, **kw):
        """history: list of (day, DataFrame) or of DataFrames (one per past batch, oldest first). At least 5 batches.
        refs: {name: set of valid keys} for reference tables (optional)."""
        hist = [(h if isinstance(h, tuple) else (None, h)) for h in history]
        if len(hist) < 5:
            raise ValueError("need at least 5 past batches to learn from, got %d" % len(hist))
        refs = refs or {}
        rules = R.mine(hist, refs) if all(d is not None for d, _ in hist) else \
            [r for r in R.mine([(pd.Timestamp("1970-01-01"), df) for _, df in hist], refs) if r["type"] != "batch_day"]
        return cls(rules, DriftLog.fit(hist), ref_names=refs.keys(), **kw)

    # ---- checking ----
    def check(self, df, day=None, refs=None):
        refs = refs or {}
        missing = [n for n in self.ref_names if n not in refs and any(r.get("ref") == n for r in self.rules)]
        if missing:
            raise ValueError("reference tables needed for checking: %s" % ", ".join(missing))
        rules = [r for r in self.rules if day is not None or r["type"] != "batch_day"]
        absent = [r for r in rules if any(c not in df.columns for c in R_columns(r))]
        present = [r for r in rules if r not in absent]
        br = R.check(present, df, day, refs)
        breaks = [Break(R.describe(i), rate, i["hist_max"], lvl) for i, rate, lvl in br]
        breaks += [Break(R.describe(r) + " (column missing)", 1.0, r["hist_max"], "clear") for r in absent]
        z, where = self.drift.score(df) if self.drift else (0.0, "")
        reasons = []
        if any(b.level == "clear" for b in breaks):
            reasons.append("%d rule(s) clearly broken" % sum(b.level == "clear" for b in breaks))
        elif breaks and z > self.drift_warn:
            reasons.append("rule(s) slightly broken while drift is unusual")
        if z > self.drift_block:
            reasons.append("extreme drift (z %.1f on %s)" % (z, where))
        return Verdict(bool(reasons), reasons, sorted(breaks, key=lambda b: -b.rate), z, where)

    def describe(self):
        return ["%-60s history at most %.4f" % (R.describe(r), r["hist_max"]) for r in self.rules]

    # ---- saving: rules are frozen in a file and never re-learned from checked batches ----
    def to_dict(self):
        return dict(format=FORMAT, drift_warn=self.drift_warn, drift_block=self.drift_block, ref_names=self.ref_names,
                    rules=[R.to_dict(r) for r in self.rules], drift=self.drift.to_dict() if self.drift else None)

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=1)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("format") != FORMAT:
            raise ValueError("unknown rules file format")
        return cls(d["rules"], DriftLog.from_dict(d["drift"]) if d["drift"] else None,
                   d["drift_warn"], d["drift_block"], d["ref_names"])


def R_columns(r):
    cols = [r.get("a")] + ([r["b"]] if "b" in r else []) + list(r.get("parts", [])) + list(r.get("when", {}))
    return [c for c in cols if c is not None]
