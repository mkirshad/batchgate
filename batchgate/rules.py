"""Rule mining: find rules that held (almost) exactly in every past batch, then check a new batch against them.

Generic: nothing here knows the dataset. Column kinds are inferred: float -> numeric, datetime -> time, integer,
text or true/false with few values -> code (integer or text keys with many values are still checked against
reference tables, uniqueness and lookups). Rule kinds:

  sum                target == sum of a subset of other numeric columns (within 1 cent), missing parts counted as 0;
                     learned per group of one or two code columns when no single sum holds everywhere
  reference          a key column's values exist in a reference table's keys
  domain             a code column (<= 50 values) takes only values seen in history
  order              a <= b for two time columns, or two numeric columns
  zero_when          numeric b == 0 whenever code a == v
  not_null           a column is (almost) never empty
  batch_day          the date of a time column equals the batch's own day
  unique             a key column has no repeated values inside a batch
  no_duplicate_rows  no row is an exact copy of another row of the batch
  determines         each value of a goes with one value of b (store -> region), learned as a lookup

A rule is KEPT only if its violation rate stayed small (<= MAX_RATE) in EVERY history batch. Its tolerance is
frozen from history: new batches never move it.
"""
import itertools

import numpy as np
import pandas as pd

MAX_RATE = 0.02      # a rule must hold in >= 98% of rows of every history batch to be kept
MAX_PARTS = 12       # a sum target is searched over at most this many candidate part columns (2^12 subsets)
SUM_TOL = 0.011      # a sum holds on a row if it is within 1 cent (plus float rounding on large values)
KINDS = ("sum", "reference", "domain", "order", "zero_when", "not_null", "batch_day", "unique",
         "no_duplicate_rows", "determines")


def is_text(s):
    return s.dtype == object or pd.api.types.is_string_dtype(s)


def _is_key(s):
    """Whole numbers or text: the types a key or code column has."""
    return (pd.api.types.is_integer_dtype(s) or is_text(s)) and not pd.api.types.is_bool_dtype(s)


def kinds(df, overrides=None):
    k = {}
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):
            k[c] = "time"
        elif pd.api.types.is_bool_dtype(s):
            k[c] = "code"
        elif pd.api.types.is_float_dtype(s):
            v = s.dropna()
            # a float column holding a few whole numbers is a code (e.g. a rate code stored as 1.0, 2.0 ...)
            k[c] = "code" if len(v) and v.nunique() <= 20 and bool((v == v.round()).all()) else "numeric"
        elif _is_key(s):
            k[c] = "code" if s.nunique(dropna=True) <= 300 else "other"
        else:
            k[c] = "other"
    k.update({c: v for c, v in (overrides or {}).items() if c in k})
    return k


def norm_key(v):
    """One spelling for a key whatever its type: 7, 7.0 and '7' all become '7'."""
    if isinstance(v, (bool, np.bool_)):
        return str(bool(v))
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, (float, np.floating)):
        return str(int(v)) if float(v).is_integer() else repr(float(v))
    return str(v).strip()


def _in_ref(s, keys):
    """Which values of s are keys of the reference table. If almost none match as they are, the two sides may just
    be typed differently (numbers on one side, text on the other): compare them in one spelling."""
    ok = s.isin(keys)
    if len(s) and ok.mean() < 0.5:
        ok2 = s.map(norm_key).isin({norm_key(x) for x in keys})
        if ok2.mean() > ok.mean():
            return ok2
    return ok


# ---- violation rate of one rule on one batch: share of the rows it applies to that break it ----
def rate(idn, df, day=None, refs=None):
    t, a = idn["type"], idn.get("a")
    if t == "sum":
        parts = df[idn["parts"]].fillna(0).sum(axis=1)
        m = df[a].notna()
        for c, v in idn.get("when", {}).items():
            m &= df[c] == v
        if not m.any():
            return 0.0
        tgt = df.loc[m, a]
        return float(((tgt - parts[m]).abs() > SUM_TOL + 1e-9 * tgt.abs()).mean())
    if t == "reference":
        s = df[a].dropna()
        return float((~_in_ref(s, refs[idn["ref"]])).mean()) if len(s) else 0.0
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
    if t == "unique":
        s = df[a].dropna()
        return float(s.duplicated().mean()) if len(s) else 0.0
    if t == "no_duplicate_rows":
        return float(df.duplicated().mean()) if len(df) else 0.0
    if t == "determines":
        if "_map" not in idn:
            idn["_map"] = {x: y for x, y in idn["pairs"]}
        exp = df[a].map(idn["_map"])
        m = exp.notna() & df[idn["b"]].notna()            # values of a not seen in history are left to other rules
        return float((df.loc[m, idn["b"]].astype(object) != exp[m]).mean()) if m.any() else 0.0
    raise ValueError(t)


def _best_subset(X, ti, others, M):
    """Among all subsets of `others` (columns of M), the one whose row sums equal column ti most often.
    -> (share of rows where it holds, list of column indices). Ties go to the larger subset."""
    if len(X) == 0:
        return 0.0, []
    if len(X) > 2000:                                     # a sample is enough here: every rule found is then
        X = X[np.random.default_rng(0).choice(len(X), 2000, replace=False)]   # checked on all rows of every batch
    t, P = X[:, [ti]], X[:, others]
    tol = SUM_TOL + 1e-9 * np.abs(t)
    hold = np.empty(M.shape[1])
    for s in range(0, M.shape[1], 256):                   # in slices, to keep memory small
        hold[s:s + 256] = (np.abs(t - P @ M[:, s:s + 256]) <= tol).mean(axis=0)
    j = int(np.lexsort((-np.arange(M.shape[1]), M.sum(axis=0), np.round(hold, 6)))[-1])
    return float(hold[j]), [others[i] for i in np.nonzero(M[:, j])[0]]


def sum_identities(pool, num, code, need=0.98, min_support=0.02):
    """total = sum of parts, either everywhere or within groups.

    Real data often writes the same total differently in different groups (e.g. one sender folds a surcharge into
    another column). So when no single sum holds everywhere, the rows are split by one code column, then by a pair
    of code columns, and each group gets its own sum; the split that covers the most rows exactly is kept. Groups
    under min_support of the rows are left without a rule."""
    X = pool[num].fillna(0).to_numpy(dtype=np.float64)
    quick = X[np.random.default_rng(1).choice(len(X), min(len(X), 400), replace=False)]
    out, groups = [], {}
    for ti, tgt in enumerate(num):
        others = [j for j in range(len(num)) if j != ti]
        if len(others) < 2:
            continue
        if len(others) > MAX_PARTS:
            # too many columns to try every subset: keep the ones most related to the target (by |correlation|)
            with np.errstate(invalid="ignore", divide="ignore"):
                cor = np.nan_to_num(np.abs(np.corrcoef(X[:, [ti] + others].T)[0, 1:]))
            others = [others[i] for i in np.argsort(-cor, kind="stable")[:MAX_PARTS]]
        subs = [s for r in range(2, len(others) + 1) for s in itertools.combinations(range(len(others)), r)]
        M = np.zeros((len(others), len(subs)), dtype=np.float64)
        for c, s in enumerate(subs):
            M[list(s), c] = 1
        if _best_subset(quick, ti, others, M)[0] < 0.3:   # a quick look on a few rows: clearly not a total
            continue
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
            if cols not in groups:                        # group number of every row; -1 where a key is empty
                groups[cols] = pool.groupby(list(cols), observed=True, sort=False).ngroup().to_numpy()
            gid = groups[cols]
            ids, counts = np.unique(gid[gid >= 0], return_counts=True)
            found, cover = [], 0.0
            for g, n in sorted(zip(ids, counts), key=lambda x: -x[1]):
                sup = n / len(pool)
                if sup < min_support:
                    break
                m = gid == g
                h, p = _best_subset(X[m], ti, others, M)
                if h >= need:
                    key = pool.iloc[int(np.argmax(m))]
                    found.append(dict(type="sum", a=tgt, parts=[num[j] for j in p],
                                      when={c: (key[c].item() if hasattr(key[c], "item") else key[c]) for c in cols}))
                    cover += sup
            if cover > best[0] + 0.05:
                best = (cover, found)
        out += best[1]
    return out


def candidates(hist, refs, skip=(), overrides=None):
    """Candidate rules from the pooled history (a sample of rows)."""
    pool = pd.concat([df.sample(min(len(df), 3000), random_state=0) for _, df in hist], ignore_index=True)
    last = hist[-1][1]
    k = kinds(pool, overrides)
    # float columns holding a few whole numbers count as codes AND as numbers (a fee of exactly 1.00 is both)
    num = [c for c, v in k.items() if v == "numeric" or (v == "code" and pd.api.types.is_float_dtype(pool[c]))]
    code = [c for c, v in k.items() if v == "code"]
    time = [c for c, v in k.items() if v == "time"]
    # key columns: codes, and whole-number or text columns with many values (e.g. thousands of airport ids)
    keycols = code + [c for c, v in k.items() if v == "other" and _is_key(pool[c])]
    out = []
    if "sum" not in skip:
        out += sum_identities(pool, num, code)
    if "reference" not in skip:
        for c in keycols:
            for rn, keys in refs.items():
                # a column refers to a table only if it holds most of its values AND uses many of its keys: a good
                # share of a small table, or at least 100 keys of a big one (a 1-to-6 code would otherwise "refer"
                # to any table whose keys start at 1; a real key column uses only part of a big national list)
                if _in_ref(pool[c].dropna(), keys).mean() >= 0.95 and pool[c].nunique() >= min(0.3 * len(keys), 100):
                    out.append(dict(type="reference", a=c, ref=rn))
    if "domain" not in skip:
        for c in code:
            if pool[c].nunique() <= 50:
                out.append(dict(type="domain", a=c))
    if "order" not in skip:
        for a, b in itertools.permutations(time, 2):
            out.append(dict(type="order", a=a, b=b))
        P = pool[num].to_numpy(dtype=np.float64)
        for i, j in itertools.permutations(range(len(num)), 2):
            x, y = P[:, i], P[:, j]
            with np.errstate(invalid="ignore"):
                if ((x <= y) | np.isnan(x) | np.isnan(y)).mean() >= 0.99 and (x < y).mean() > 0.05:
                    out.append(dict(type="order", a=num[i], b=num[j]))
    if "zero_when" not in skip:
        for a in code:
            vc = pool[a].value_counts(normalize=True)
            for v in vc[(vc >= 0.01) & (vc.index.notna())].index:
                m = pool[a] == v
                for b in num:
                    if b == a:
                        continue
                    if (pool.loc[m, b].fillna(0).abs() <= 0.0001).mean() >= 0.99 and (pool.loc[~m, b].fillna(0).abs() > 0.0001).mean() > 0.2:
                        out.append(dict(type="zero_when", a=a, v=v.item() if hasattr(v, "item") else v, b=b))
    if "not_null" not in skip:
        for c in pool.columns:
            if pool[c].isna().mean() <= 0.01:
                out.append(dict(type="not_null", a=c))
    if "batch_day" not in skip:
        for c in time:
            out.append(dict(type="batch_day", a=c))
    if "unique" not in skip:
        for c in last.columns:
            s = last[c].dropna()
            if _is_key(last[c]) and len(s) >= 30 and s.duplicated().mean() <= 0.001:
                out.append(dict(type="unique", a=c))
    if "no_duplicate_rows" not in skip:
        out.append(dict(type="no_duplicate_rows"))
    if "determines" not in skip:
        deps = [c for c in code if 2 <= pool[c].nunique() <= 50]
        for a in keycols:
            na = pool[a].nunique()
            if na < 2 or na > 20000 or na > len(pool) / 5:        # a must repeat, or it "decides" everything
                continue
            for b in deps:
                if a == b:
                    continue
                sub = pool[[a, b]].dropna()
                if len(sub) < 100 or 1 - sub[b].value_counts(normalize=True).iloc[0] < 0.05:
                    continue                                       # b is almost one value: nothing to decide
                cnt = sub.groupby([a, b], observed=True).size()
                if cnt.groupby(level=0).max().sum() / len(sub) >= 0.99:
                    out.append(dict(type="determines", a=a, b=b))
    return out


def _lookup(hist, a, b):
    """The value of b that goes with each value of a, over all of history."""
    allh = pd.concat([df[[a, b]] for _, df in hist], ignore_index=True).dropna()
    cnt = allh.groupby([a, b], observed=True).size().reset_index(name="n").sort_values("n")
    top = cnt.drop_duplicates(a, keep="last")
    return [[_plain(x), _plain(y)] for x, y in zip(top[a], top[b])]


def mine(hist, refs, skip=(), overrides=None):
    """hist: list of (day, DataFrame). Returns the rules that held in every history batch, each with its worst
    history violation rate (the frozen tolerance). skip: rule kinds to leave out. overrides: {column: kind}."""
    kept = []
    for idn in candidates(hist, refs, skip, overrides):
        if idn["type"] == "domain":
            idn["values"] = sorted(set(pd.concat([df[idn["a"]].dropna() for _, df in hist]).unique().tolist()))
        if idn["type"] == "determines":
            idn["pairs"] = _lookup(hist, idn["a"], idn["b"])
        rates = [rate(idn, df, day, refs) for day, df in hist]
        if max(rates) <= MAX_RATE:
            idn["hist_max"] = max(rates)
            kept.append(idn)
    return kept


def level(r, h):
    """How badly a rule with history tolerance h is broken at rate r: 'clear', 'slight' or None."""
    if r > max(3 * h, h + 0.01):
        return "clear"
    if r > max(1.5 * h, h + 0.002):
        return "slight"
    return None


def check(ids, df, day, refs):
    """-> list of (rule, rate, level) for rules broken in this batch. level 'clear' or 'slight'."""
    out = []
    for idn in ids:
        r = rate(idn, df, day, refs)
        lv = level(r, idn["hist_max"])
        if lv:
            out.append((idn, r, lv))
    return out


def columns(idn):
    """The columns a rule reads."""
    cols = [idn.get("a")] + ([idn["b"]] if "b" in idn else []) + list(idn.get("parts", [])) + list(idn.get("when", {}))
    return [c for c in cols if c is not None]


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
    if t == "unique":
        return "%s has no repeated values" % idn["a"]
    if t == "no_duplicate_rows":
        return "no fully duplicated rows"
    if t == "determines":
        return "each %s has one %s (%d known)" % (idn["a"], idn["b"], len(idn["pairs"]))
    return "date(%s) = batch day" % idn["a"]


def _plain(v):
    """numpy / pandas scalars -> plain Python, so rules can be saved as JSON."""
    if isinstance(v, dict):
        return {str(a): _plain(b) for a, b in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if hasattr(v, "item"):
        return v.item()
    return v


def to_dict(idn):
    return {k: _plain(v) for k, v in idn.items() if not k.startswith("_")}
