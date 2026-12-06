"""Drift log: simple metric z-scores against past batches."""
import numpy as np
import pandas as pd
from .rules import kinds


def metrics(df, cols, extra=()):
    m = {"rows": float(len(df))}
    for c in extra:                                  # completeness_all: every other column, whatever its kind
        if c in df.columns:
            m[c + ".complete"] = float(df[c].notna().mean()) if len(df) else 0.0
    for c in cols:
        if c not in df.columns:                      # a lost column shows up as missing metrics
            continue
        s = df[c]
        m[c + ".complete"] = float(s.notna().mean())
        m[c + ".distinct"] = float(s.nunique())
        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            m[c + ".mean"] = float(s.mean()) if s.notna().any() else 0.0
            m[c + ".sd"] = float(s.std()) if s.notna().sum() > 1 else 0.0
    return m


class DriftLog:
    """Coarse drift: per batch, row count and per column completeness, distinct count, mean and sd, each as a
    z-score against the past batches (the style of Deequ's OnlineNormal check). Kept as a log and as a last-resort
    block for extreme changes; ordinary drift never blocks a batch on its own."""

    def __init__(self, cols, mu, sd, extra=()):
        self.cols, self.mu, self.sd = cols, pd.Series(mu, dtype=float), pd.Series(sd, dtype=float)
        self.extra = list(extra)

    @classmethod
    def fit(cls, hist, all_columns=False, k=None):
        """k: column kinds; without it they are read from the first batch (as 0.2 did)."""
        k = k or kinds(hist[0][1])
        cols = [c for c, v in k.items() if v in ("numeric", "code")]
        extra = [c for c in k if c not in cols] if all_columns else []
        H = pd.DataFrame([metrics(df, cols, extra) for _, df in hist])
        return cls(cols, H.mean(), H.std().replace(0, np.nan), extra)

    def to_dict(self):
        d = dict(cols=self.cols, mu={k: float(v) for k, v in self.mu.items()},
                 sd={k: (None if pd.isna(v) else float(v)) for k, v in self.sd.items()})
        if self.extra:
            d["extra"] = self.extra
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(d["cols"], d["mu"], {k: (np.nan if v is None else v) for k, v in d["sd"].items()}, d.get("extra", ()))

    def zscores(self, df):
        z = ((pd.Series(metrics(df, self.cols, self.extra)) - self.mu) / self.sd).abs().replace([np.inf], np.nan).fillna(0)
        return z.reindex(self.mu.index).fillna(1e6)       # a metric missing from the batch = an anomaly

    def score(self, df):
        """-> (max |z|, metric name)"""
        z = self.zscores(df)
        return float(z.max()), str(z.idxmax())

    def score_parts(self, df):
        """-> {"base": (z, metric) over number and code columns, "completeness_all": (z, metric) over the rest}"""
        z = self.zscores(df)
        add = [m for m in z.index if m.rsplit(".", 1)[0] in self.extra]
        out = {"base": (float(z.drop(add).max()), str(z.drop(add).idxmax()))}
        if add:
            out["completeness_all"] = (float(z[add].max()), str(z[add].idxmax()))
        return out
