"""Drift log: simple metric z-scores against past batches."""
import numpy as np
import pandas as pd
from .rules import kinds


def metrics(df, cols):
    m = {"rows": float(len(df))}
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

    def __init__(self, cols, mu, sd):
        self.cols, self.mu, self.sd = cols, pd.Series(mu, dtype=float), pd.Series(sd, dtype=float)

    @classmethod
    def fit(cls, hist):
        cols = [c for c, k in kinds(hist[0][1]).items() if k in ("numeric", "code")]
        H = pd.DataFrame([metrics(df, cols) for _, df in hist])
        return cls(cols, H.mean(), H.std().replace(0, np.nan))

    def to_dict(self):
        return dict(cols=self.cols, mu={k: float(v) for k, v in self.mu.items()},
                    sd={k: (None if pd.isna(v) else float(v)) for k, v in self.sd.items()})

    @classmethod
    def from_dict(cls, d):
        return cls(d["cols"], d["mu"], {k: (np.nan if v is None else v) for k, v in d["sd"].items()})

    def score(self, df):
        """-> (max |z|, metric name)"""
        z = ((pd.Series(metrics(df, self.cols)) - self.mu) / self.sd).abs().replace([np.inf], np.nan).fillna(0)
        z = z.reindex(self.mu.index).fillna(1e6)          # a metric missing from the batch = an anomaly
        return float(z.max()), str(z.idxmax())
