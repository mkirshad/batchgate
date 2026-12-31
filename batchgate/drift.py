"""Drift log: simple metric z-scores against past batches.

A log is judged by the form it was written in. Form 1 is every rules file from before 0.6.0, judged as it always was.
Form 2, written by every new fit:
  - more rows than history is growth, not drift: a row count above its mean gives no z, and in such a batch a count of
    different values above its mean is judged as if the batch had the usual rows (more rows bring more of them)
  - limits are wider for a short history (widen)
  - a metric with no spread in history gives no z, and infinite values are left out of mean and sd
  - the row count always has a spread, at least ROWS_SPREAD of its mean: a feed with the same number of rows every
    day still sees rows go missing. A count of different values that moved at all in history has the same floor, so
    on a steady feed a batch a few percent short is not blocked
"""
import numpy as np
import pandas as pd
from .rules import kinds

NO_SPREAD = 1e-9     # form 2: a spread under this share of the mean is rounding, not spread
ROWS_SPREAD = 0.01   # form 2: the spread of the row count, and of a count that moves, is at least this share of its mean
# 99.865th percentile of Student's t with n - 1 degrees of freedom, times sqrt(1 + 1/n), over the same for n = 30
WIDEN = {5: 2.17, 6: 1.78, 7: 1.57, 8: 1.44, 9: 1.35, 10: 1.29, 11: 1.24, 12: 1.2, 13: 1.17, 14: 1.15, 15: 1.13,
         16: 1.11, 17: 1.09, 18: 1.08, 19: 1.07, 20: 1.06, 21: 1.05, 22: 1.04, 23: 1.04, 24: 1.03, 25: 1.02, 26: 1.02,
         27: 1.01, 28: 1.01}


def widen(batches):
    """How much wider the limits are for a history of this many batches: every z is divided by it."""
    return WIDEN.get(max(batches, min(WIDEN)), 1.0)


def metrics(df, cols, extra=(), finite=True):
    """finite: leave infinite values out of mean and sd."""
    m = {"rows": float(len(df))}
    for c in extra:                                  # completeness_all: every other column, whatever its kind
        if c in df.columns:
            m[c + ".complete"] = float(df[c].notna().mean()) if len(df) else 0.0
    for c in cols:
        if c not in df.columns:                      # a lost column has no metrics, and so no z
            continue
        s = df[c]
        m[c + ".complete"] = float(s.notna().mean())
        m[c + ".distinct"] = float(s.nunique())
        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            if pd.api.types.is_float_dtype(s):
                x = s.to_numpy(dtype="float64", na_value=np.nan)
                inf = np.isinf(x)
                if finite:
                    s = s[~inf]
                elif inf.any():                      # read as a plain column: a nullable one stops here
                    s = pd.Series(x)
            m[c + ".mean"] = float(s.mean()) if s.notna().any() else 0.0
            m[c + ".sd"] = float(s.std()) if s.notna().sum() > 1 else 0.0
    return m


class DriftLog:
    """Coarse drift: per batch, row count and per column completeness, distinct count, mean and sd, each as a
    z-score against the past batches (the style of Deequ's OnlineNormal check). Kept as a log and as a last-resort
    block for extreme changes; ordinary drift never blocks a batch on its own."""

    def __init__(self, cols, mu, sd, extra=(), form=1, batches=None, rows_min=None, rows_max=None):
        self.cols, self.mu, self.sd = cols, pd.Series(mu, dtype=float), pd.Series(sd, dtype=float)
        self.extra = list(extra)
        self.form, self.batches, self.rows_min, self.rows_max = form, batches, rows_min, rows_max

    @classmethod
    def fit(cls, hist, all_columns=False, k=None):
        """k: column kinds; without it they are read from the first batch (as 0.2 did)."""
        k = k or kinds(hist[0][1])
        cols = [c for c, v in k.items() if v in ("numeric", "code")]
        extra = [c for c in k if c not in cols] if all_columns else []
        H = pd.DataFrame([metrics(df, cols, extra) for _, df in hist])
        mu, sd, rows = H.mean(), H.std(), [len(df) for _, df in hist]
        sd = sd.where(sd > NO_SPREAD * mu.abs().clip(lower=1))
        sd["rows"] = max(float(np.std(rows, ddof=1)), ROWS_SPREAD * mu["rows"])
        counts = [c + ".distinct" for c in cols]
        sd[counts] = sd[counts].clip(lower=ROWS_SPREAD * mu[counts])          # one with no spread stays without
        return cls(cols, mu, sd, extra, 2, len(hist), min(rows), max(rows))

    def to_dict(self):
        d = dict(cols=self.cols, mu={k: float(v) for k, v in self.mu.items()},
                 sd={k: (None if pd.isna(v) else float(v)) for k, v in self.sd.items()})
        if self.extra:
            d["extra"] = self.extra
        if self.form != 1:
            d.update(form=self.form, batches=self.batches, rows_min=self.rows_min, rows_max=self.rows_max)
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(d["cols"], d["mu"], {k: (np.nan if v is None else v) for k, v in d["sd"].items()}, d.get("extra", ()),
                   d.get("form", 1), d.get("batches"), d.get("rows_min"), d.get("rows_max"))

    def zscores(self, df):
        today = pd.Series(metrics(df, self.cols, self.extra, finite=self.form != 1))
        # a metric the batch lacks gives no z: a broken rule, or a note about the batch, says that its column is lost
        z = ((today - self.mu) / self.sd).abs().replace([np.inf], np.nan).fillna(0).reindex(self.mu.index)
        if self.form == 1:
            return z
        if len(df) > self.mu["rows"]:                     # growth is not a fault
            z["rows"] = 0.0
            counts = [c + ".distinct" for c in self.cols if c in df.columns]
            up = [m for m in counts if today[m] > self.mu[m]]
            if up:                                        # judged as if the batch had the usual rows
                usual = today[up] * self.mu["rows"] / len(df)
                z[up] = ((usual - self.mu[up]) / self.sd[up]).clip(lower=0).fillna(0)
        return z / widen(self.batches)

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
