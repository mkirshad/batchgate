"""Rule mining: find rules that held (almost) exactly in every past batch, then check a new batch against them.

Generic: nothing here knows the dataset. Column kinds are inferred: float -> numeric, datetime -> time,
integer or text with few values -> code (integer or text keys with many values are still checked against references). Identity kinds:

  sum        target == sum of a subset of other numeric columns (within 1 cent), missing parts counted as 0
  reference  a code column's values exist in a reference table's keys
  domain     a code column (<= 50 values) takes only values seen in history
  order      a <= b for two time columns, or two numeric columns
  zero_when  numeric b == 0 whenever code a == v
  not_null   a column is (almost) never empty
  batch_day  the date of a time column equals the batch's own day

An identity is KEPT only if its violation rate stayed small (<= max_rate) in EVERY history batch. Its tolerance is
frozen from history: new batches never move it.
"""
import itertools
import numpy as np
import pandas as pd

MAX_RATE = 0.02      # an identity must hold in >= 98% of rows of every history batch to be kept
MAX_PARTS = 12       # a sum target is searched over at most this many candidate part columns (2^12 subsets)


def kinds(df):
    k = {}
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):
            k[c] = "time"
        elif pd.api.types.is_float_dtype(s):
            v = s.dropna()
            # a float column holding a few whole numbers is a code (e.g. a rate code stored as 1.0, 2.0 ...)
            k[c] = "code" if len(v) and v.nunique() <= 20 and bool((v == v.round()).all()) else "numeric"
        elif pd.api.types.is_integer_dtype(s) or s.dtype == object or str(s.dtype).startswith("string"):
            k[c] = "code" if s.nunique(dropna=True) <= 300 else "other"
        else:
            k[c] = "other"
    return k


# ---- violation rate of one identity on one batch: share of the rows it applies to that break it ----
def rate(idn, df, day=None, refs=None):
    t, a = idn["type"], idn.get("a")
    if t == "sum":
        parts = df[idn["parts"]].fillna(0).sum(axis=1)
        m = df[a].notna()
        for c, v in idn.get("when", {}).items():
            m &= df[c] == v
        return float(((df.loc[m, a] - parts[m]).abs() > 0.011).mean()) if m.any() else 0.0
    if t == "reference":
        s = df[a].dropna()
        return float((~s.isin(refs[idn["ref"]])).mean()) if len(s) else 0.0
    if t == "domain":
        s = df[a].dropna()
        return float((~s.isin(idn["values"])).mean()) if len(s) else 0.0
    if t == "order":
        m = df[a].notna() & df[idn["b"]].notna()
        return float((df.loc[m, a] > df.loc[m, idn["b"]]).mean()) if m.any() else 0.0
    if t == "zero_when":
        m = df[a] == idn["v"]
        return float((df.loc[m, idn["b"]].fillna(0).abs() > 0.0001).mean()) if m.sum() >= 30 else 0.0
    if t == "not_null":
        return float(df[a].isna().mean())
    if t == "batch_day":
        return float((df[a].dt.normalize() != pd.Timestamp(day)).mean())
    raise ValueError(t)


def _best_subset(X, ti, others, M):
    """Among all subsets of `others` (columns of M), the one whose row sums equal column ti most often.
    -> (share of rows where it holds, list of column indices). Ties go to the larger subset."""
    if len(X) == 0:
        return 0.0, []
    if len(X) > 8000:
        X = X[np.random.default_rng(0).choice(len(X), 8000, replace=False)]
    hold = (np.abs(X[:, [ti]] - X[:, others] @ M) <= 0.011).mean(axis=0)
    j = max(range(M.shape[1]), key=lambda c: (round(float(hold[c]), 6), M[:, c].sum()))
    return float(hold[j]), [others[i] for i in np.nonzero(M[:, j])[0]]


def sum_identities(pool, num, code, need=0.98, min_support=0.02):
    """total = sum of parts, either everywhere or within groups.

    Real data often writes the same total differently in different groups (e.g. one sender folds a surcharge into
    another column). So when no single sum holds everywhere, the rows are split by one code column, then by a pair
    of code columns, and each group gets its own sum; the split that covers the most rows exactly is kept. Groups
    under min_support of the rows are left without an identity."""
    X = pool[num].fillna(0).to_numpy(dtype=np.float32)
    out = []
    for ti, tgt in enumerate(num):
        others = [j for j in range(len(num)) if j != ti]
        if len(others) > MAX_PARTS:
            # too many columns to try every subset: keep the ones most related to the target (by |correlation|)
            cor = np.nan_to_num(np.abs(np.corrcoef(X[:, [ti] + others].T)[0, 1:]))
            others = [others[i] for i in np.argsort(-cor, kind="stable")[:MAX_PARTS]]
        subs = [s for r in range(2, len(others) + 1) for s in itertools.combinations(range(len(others)), r)]
        M = np.zeros((len(others), len(subs)), dtype=np.float32)
        for c, s in enumerate(subs):
            M[list(s), c] = 1
        hold, parts = _best_subset(X, ti, others, M)
        if hold >= need:
            out.append(dict(type="sum", a=tgt, parts=[num[j] for j in parts], when={}))
            continue
        if hold < 0.5:                 # no sum is even roughly there: this column is not a total
            continue
        best = (0.0, [])
        splits = [(c,) for c in code if pool[c].nunique() <= 20]
        splits += [p for p in itertools.combinations([s[0] for s in splits], 2)]
        for cols in splits:
            if len(cols) == 2 and best[0] >= 0.9:
                break
            keys = pool[list(cols)].astype("object").where(pool[list(cols)].notna(), None)
            grp = keys.apply(tuple, axis=1)
            share = grp.value_counts(normalize=True)
            found, cover = [], 0.0
            for g, sup in share.items():
                if sup < min_support or any(v is None for v in g):
                    continue
                m = (grp == g).to_numpy()
                h, p = _best_subset(X[m], ti, others, M)
                if h >= need:
                    found.append(dict(type="sum", a=tgt, parts=[num[j] for j in p],
                                      when={c: (v.item() if hasattr(v, "item") else v) for c, v in zip(cols, g)}))
                    cover += sup
            if cover > best[0] + 0.05:
                best = (cover, found)
        out += best[1]
    return out


def candidates(hist, refs):
    """Candidate identities from the pooled history (a sample of rows)."""
    pool = pd.concat([df.sample(min(len(df), 3000), random_state=0) for _, df in hist], ignore_index=True)
    k = kinds(pool)
    # float columns holding a few whole numbers count as codes AND as numbers (a fee of exactly 1.00 is both)
    num = [c for c, v in k.items() if v == "numeric" or (v == "code" and pd.api.types.is_float_dtype(pool[c]))]
    code = [c for c, v in k.items() if v == "code"]
    time = [c for c, v in k.items() if v == "time"]
    out = []
    # sum identities: for each target, the subset of other numeric columns whose sum matches it best
    out += sum_identities(pool, num, code)
    # reference checks also run on whole-number or text key columns with many values (e.g. thousands of airport ids)
    keycols = code + [c for c, v in k.items() if v == "other" and not pd.api.types.is_float_dtype(pool[c])
                      and not pd.api.types.is_datetime64_any_dtype(pool[c])]
    for c in keycols:
        for rn, keys in refs.items():
            # a code column refers to a table only if it holds most of its values AND uses many of its keys: a good
            # share of a small table, or at least 100 keys of a big one (a 1-to-6 code would otherwise "refer" to any
            # table whose keys start at 1; a real key column uses only part of a big national list)
            if pool[c].dropna().isin(keys).mean() >= 0.95 and pool[c].nunique() >= min(0.3 * len(keys), 100):
                out.append(dict(type="reference", a=c, ref=rn))
    for c in code:
        if pool[c].nunique() <= 50:
            out.append(dict(type="domain", a=c))
    for a, b in itertools.permutations(time, 2):
        out.append(dict(type="order", a=a, b=b))
    for a, b in itertools.permutations(num, 2):
        if ((pool[a] <= pool[b]) | pool[a].isna() | pool[b].isna()).mean() >= 0.99 and (pool[a] < pool[b]).mean() > 0.05:
            out.append(dict(type="order", a=a, b=b))
    for a in code:
        vc = pool[a].value_counts(normalize=True)
        for v in vc[(vc >= 0.01) & (vc.index.notna())].index:
            m = pool[a] == v
            for b in num:
                if b == a:
                    continue
                if (pool.loc[m, b].fillna(0).abs() <= 0.0001).mean() >= 0.99 and (pool.loc[~m, b].fillna(0).abs() > 0.0001).mean() > 0.2:
                    out.append(dict(type="zero_when", a=a, v=v.item() if hasattr(v, "item") else v, b=b))
    for c in pool.columns:
        if pool[c].isna().mean() <= 0.01:
            out.append(dict(type="not_null", a=c))
    for c in time:
        out.append(dict(type="batch_day", a=c))
    return out


def mine(hist, refs):
    """hist: list of (day, DataFrame). Returns the identities that held in every history batch, each with its
    worst history violation rate (the frozen tolerance)."""
    kept = []
    for idn in candidates(hist, refs):
        if idn["type"] == "domain":
            idn["values"] = sorted(set(pd.concat([df[idn["a"]].dropna() for _, df in hist]).unique().tolist()))
        rates = [rate(idn, df, day, refs) for day, df in hist]
        if max(rates) <= MAX_RATE:
            idn["hist_max"] = max(rates)
            kept.append(idn)
    return kept


def check(ids, df, day, refs):
    """-> list of (identity, rate, level) for identities broken in this batch. level 'clear' or 'slight'."""
    out = []
    for idn in ids:
        r = rate(idn, df, day, refs)
        h = idn["hist_max"]
        if r > max(3 * h, h + 0.01):
            out.append((idn, r, "clear"))
        elif r > max(1.5 * h, h + 0.002):
            out.append((idn, r, "slight"))
    return out


def describe(idn):
    t = idn["type"]
    if t == "sum":
        w = idn.get("when") or {}
        return "%s = %s%s" % (idn["a"], " + ".join(idn["parts"]),
                              (" when " + ", ".join("%s=%s" % kv for kv in w.items())) if w else "")
    if t == "reference":
        return "%s in %s" % (idn["a"], idn["ref"])
    if t == "domain":
        return "%s in its %d known values" % (idn["a"], len(idn["values"]))
    if t == "order":
        return "%s <= %s" % (idn["a"], idn["b"])
    if t == "zero_when":
        return "%s = 0 when %s = %s" % (idn["b"], idn["a"], idn["v"])
    if t == "not_null":
        return "%s never empty" % idn["a"]
    return "date(%s) = batch day" % idn["a"]


def _plain(v):
    """numpy / pandas scalars -> plain Python, so rules can be saved as JSON."""
    if hasattr(v, "item"):
        return v.item()
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    return v


def to_dict(idn):
    d = {}
    for k, v in idn.items():
        if isinstance(v, dict):
            d[k] = {str(a): _plain(b) for a, b in v.items()}
        elif isinstance(v, (list, tuple)):
            d[k] = [_plain(x) for x in v]
        else:
            d[k] = _plain(v)
    return d
