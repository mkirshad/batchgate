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
  constant           an amount column that held one value in all of history still holds it (rate is always 0.175)

Three more kinds are experimental and learned only when asked for (Gate.fit(..., add=[...]), --add):

  product            target == k * x * y for two other number columns (amount = qty x price; liters =
                     0.001 x qty x ml), rows with an empty target or factor left out; learned per group of one
                     code column when it holds only in some groups
  non_negative       a numeric column has no value below 0 (price never negative); inside one group of a code
                     column (amount never negative when kind=sale) its break is a note and never blocks
  not_after_day      no date of a time column is after the batch's own day, for feeds with late rows; learned for
                     time columns that have no batch_day rule

A rule is KEPT only if its violation rate stayed small (<= MAX_RATE, or 1 - min_hold when that is given) in EVERY
history batch. Its tolerance is frozen from history: new batches never move it.

broken_rows() is the one definition of a broken row: the rate of a rule, the count in a verdict and the rows listed
by Gate.bad_rows all come from it.
"""
import itertools

import numpy as np
import pandas as pd

MAX_RATE = 0.02      # a rule must hold in >= 98% of rows of every history batch to be kept
MAX_PARTS = 12       # a sum target is searched over at most this many candidate part columns (2^12 subsets)
SUM_TOL = 0.011      # a sum holds on a row if it is within 1 cent (plus float rounding on large values)
CONSTANT_TOL = 1e-7  # a value this near a constant, as a share of it, is the constant (float32 rounds within 6e-8)
KINDS = ("sum", "reference", "domain", "order", "zero_when", "not_null", "batch_day", "unique",
         "no_duplicate_rows", "determines", "constant")
EXPERIMENTAL = ("product", "non_negative", "not_after_day")      # rule kinds learned only when asked for
NEEDS_DAY = ("batch_day", "not_after_day")         # not checked when the batch comes without its day

# product and non_negative (MIN_ROWS also for constant)
MODE_MAX = 0.97      # a factor whose most frequent value covers more of its rows takes part in no product
MOVE_MIN = 1.05      # a factor's 99th percentile (in size) must be at least this times its 1st
SPREAD_MIN = 1.0     # a target's 90th percentile less its 10th must be at least this
MIN_ROWS = 30        # a pair needs this many rows; a never-negative group, or a constant, this many values in every past batch
MIN_NONZERO = 0.3    # a pair needs this share of its rows non-zero on both sides
QUICK_HOLD = 0.3     # on the quick look, a pair that holds on less is dropped
GROUP_FROM = 0.5     # a pair that holds on this share (and under 1 - MAX_RATE) is looked at inside groups
GROUP_MIN = 0.02     # a group must hold at least this share of the rows
GROUP_VALUES = 20    # group columns are code columns with at most this many values
MAX_FACTORS = 40     # a target is tried with at most this many factor columns: the ones nearest to it in size
K_DIGITS = (6, 12)   # a fixed number keeps the fewest significant digits, in this range, that hold as often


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


# ---- the rows of a batch one rule applies to, and those that break it ----
def broken_rows(idn, df, day=None, refs=None):
    """-> (on, bad), one True or False for each row of df: the rows the rule applies to, and the rows that break it."""
    on = _applies(idn, df)
    bad = np.zeros(len(df), dtype=bool)
    if on.any():
        bad[on] = _breaks(idn, df, on, day, refs)
    return on, bad


def rate(idn, df, day=None, refs=None):
    """The share of the rows the rule applies to that break it."""
    return _share(*broken_rows(idn, df, day, refs))


def _share(on, bad):
    return int(bad.sum()) / int(on.sum()) if on.any() else 0.0


def _bool(s):
    """A True/False column as a numpy array, empty as False (also for pandas' nullable types)."""
    return s.to_numpy(dtype=bool, na_value=False)


def _applies(idn, df):
    t, a = idn["type"], idn.get("a")
    if t in ("not_null", "batch_day", "no_duplicate_rows"):
        return np.ones(len(df), dtype=bool)
    if t == "zero_when":
        on = _bool(df[a] == idn["v"])
        return on if on.sum() >= 30 else np.zeros(len(df), dtype=bool)
    if t == "determines":                                 # values of a not seen in history are left to other rules
        return _bool(_looked_up(idn, df).notna() & df[idn["b"]].notna())
    on = _bool(df[a].notna())
    if t == "order":
        on = on & _bool(df[idn["b"]].notna())
    if t == "product":
        on = on & _bool(df[idn["parts"][0]].notna()) & _bool(df[idn["parts"][1]].notna())
    for c, v in (idn.get("when") or {}).items():
        on = on & _bool(df[c] == v)
    return on


def _breaks(idn, df, on, day, refs):
    """For the rows a rule applies to (at least one): which of them break it."""
    t, a = idn["type"], idn.get("a")
    if t == "no_duplicate_rows":
        if not len(df.columns):                           # rows of nothing repeat nothing; pandas 3.0 gives no answer
            return np.zeros(len(df), dtype=bool)
        return _bool(df.duplicated())                     # the later copies
    s = df[a][on]
    if t == "sum":
        parts = df[idn["parts"]].fillna(0).sum(axis=1)
        return _bool((s - parts[on]).abs() > SUM_TOL + 1e-9 * s.abs())
    if t == "reference":
        return ~_bool(_in_ref(s, refs[idn["ref"]]))
    if t == "domain":
        return ~_bool(s.isin(idn["values"]))
    if t == "order":
        return _bool(s > df[idn["b"]][on])
    if t == "zero_when":
        return _bool(df[idn["b"]][on].fillna(0).abs() > 0.0001)
    if t == "not_null":
        return _bool(s.isna())
    if t == "batch_day":
        return _bool(s.dt.normalize() != pd.Timestamp(day))
    if t == "not_after_day":
        return _bool(s.dt.normalize() > pd.Timestamp(day))
    if t == "unique":
        return _bool(s.duplicated())                      # the later copies
    if t == "determines":
        return _bool(df[idn["b"]][on].astype(object) != _looked_up(idn, df)[on])
    if t == "constant":
        return np.abs(_num(s) - idn["v"]) > CONSTANT_TOL * abs(idn["v"])
    if t == "product":
        with np.errstate(invalid="ignore", over="ignore"):             # infinite values are noted elsewhere
            xy = _num(df[idn["parts"][0]][on]) * _num(df[idn["parts"][1]][on])
            return ~_holds(_num(s), idn["k"] * xy)
    if t == "non_negative":
        return _num(s) < 0
    raise ValueError(t)


def _looked_up(idn, df):
    """For a `determines` rule: the value history gives for each row's key, empty for a key it did not have."""
    if "_map" not in idn:
        idn["_map"] = {x: y for x, y in idn["pairs"]}
    return df[idn["a"]].map(idn["_map"])


def _num(s):
    """A column as float64 numbers, empty as NaN (also for pandas' nullable types)."""
    return s.to_numpy(dtype="float64", na_value=np.nan)


def _holds(a, b):
    """Where a equals b within a cent (plus float rounding on large values)."""
    return np.abs(a - b) <= SUM_TOL + 1e-9 * np.abs(a)


def is_note(idn):
    """A rule whose break is reported as a note and never blocks: never negative inside one group."""
    return idn["type"] == "non_negative" and bool(idn.get("when"))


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


def candidates(hist, refs, skip=(), overrides=None, need=1 - MAX_RATE):
    """Candidate rules from the pooled history (a sample of rows). need: the share of rows a sum must hold on."""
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
        out += sum_identities(pool, num, code, need)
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
    if "constant" not in skip:
        out += constants(hist, [c for c, v in k.items() if v == "numeric"])
    return out


def constants(hist, nums):
    """Amount columns that held one value in all rows of all past batches, empty cells left out. A column with under
    MIN_ROWS values in some past batch says too little: its next value may well be another."""
    out = []
    for c in nums:
        seen = set()
        for _, df in hist:
            v = _num(df[c])
            v = v[~np.isnan(v)]
            seen.update(np.unique(v)[:2].tolist())
            if len(v) < MIN_ROWS or len(seen) > 1:
                break
        else:
            if np.isfinite(min(seen)):
                out.append(dict(type="constant", a=c, v=min(seen)))
    return out


def _sig(v, digits=6):
    """A fixed number kept to so many significant digits; within 1e-9 of 1 it is exactly 1."""
    v = float("%.*g" % (digits, v))
    return 1.0 if abs(v - 1) <= 1e-9 else v


def _spread(a):
    """90th percentile less 10th: how far a target's values spread."""
    return float(np.percentile(a, 90) - np.percentile(a, 10)) if len(a) else 0.0


def _factor_ok(v):
    """A column may be a factor of a product: no one value on nearly every row, and it moves (in size).
    Looked at over the rows a rule is learned from: the whole sample, or one group."""
    v = v[np.isfinite(v)]
    if len(v) < MIN_ROWS:
        return False
    _, counts = np.unique(v, return_counts=True)
    if counts.max() / len(v) > MODE_MAX:
        return False
    lo, hi = np.percentile(np.abs(v), [1, 99])
    return hi > 0 and hi >= MOVE_MIN * lo


def _fit_k(a, xy):
    """The fixed number k of a = k * x * y, from rows with no empty value. -> (k, rows that hold) or None.
    The middle ratio first. Then least squares over the rows that hold, again while it holds on as many rows (the
    middle ratio alone is off when x * y takes few values). Then the shortest number, from 6 to 12 significant
    digits, that lies within what the rows can tell and holds as often: 0.001 stays 0.001, and 0.45359237 is not
    cut to 0.453592, which large values would break."""
    nz = (a != 0) & (xy != 0)
    if len(a) < MIN_ROWS or nz.mean() < MIN_NONZERO:
        return None
    r = a[nz] / xy[nz]
    r = r[np.isfinite(r)]
    k = float(np.median(r)) if len(r) else 0.0
    if not np.isfinite(k) or k == 0:
        return None
    h = _holds(a, k * xy)
    finite = np.isfinite(a) & np.isfinite(xy)
    for _ in range(5):
        m = h & finite
        den = float((xy[m] ** 2).sum())
        k2 = float((a[m] * xy[m]).sum()) / den if den > 0 else k
        if not np.isfinite(k2) or k2 == 0 or k2 == k:
            break
        h2 = _holds(a, k2 * xy)
        if h2.sum() < h.sum():
            break
        k, h = k2, h2
    # how sure the least-squares number is: a shorter number must lie within that, and hold as often
    m = h & finite
    den = float((xy[m] ** 2).sum())
    unsure = 5 * float(np.sqrt(np.mean((a[m] - k * xy[m]) ** 2) / den)) if den > 0 else 0.0
    slack = max(1, len(a) // 1000)
    for digits in range(K_DIGITS[0], K_DIGITS[1] + 1):
        short = _sig(k, digits)
        if abs(short - k) <= unsure + 1e-12 * abs(k):
            hs = _holds(a, short * xy)
            if hs.sum() >= h.sum() - slack:
                return short, hs
    return k, h


def _middle(R, valid):
    """The middle value of each column of R over its valid rows (NaN for a column with none)."""
    S = np.where(valid, R, np.inf)
    S.sort(axis=0)
    n = valid.sum(axis=0)
    j = np.arange(S.shape[1])
    mid = (S[np.maximum(n - 1, 0) // 2, j] + S[np.minimum(n // 2, len(S) - 1), j]) / 2
    return np.where(n > 0, mid, np.nan)


def products(pool, kinds_, need=1 - MAX_RATE):
    """target = k * x * y, everywhere or within the groups of one code column. pool: the history sample."""
    with np.errstate(invalid="ignore", over="ignore", divide="ignore"):       # infinite values are noted elsewhere
        return _products(pool, kinds_, need)


def _products(pool, kinds_, need):
    cols = list(pool.columns)
    numbers = [c for c in cols if (pd.api.types.is_integer_dtype(pool[c]) or pd.api.types.is_float_dtype(pool[c]))
               and not pd.api.types.is_bool_dtype(pool[c])]
    targets = [c for c in numbers if kinds_.get(c) == "numeric"]
    if not targets or len(numbers) < 3:
        return []
    V = np.column_stack([_num(pool[c]) for c in numbers])           # every number column, made once
    at = {c: i for i, c in enumerate(numbers)}
    factors = [c for c in numbers if _factor_ok(V[:, at[c]])]        # in the order of the table's columns
    groupcols = [c for c in cols if kinds_.get(c) == "code" and pool[c].nunique() <= GROUP_VALUES]
    gids = {}
    q = np.random.default_rng(2).choice(len(V), min(len(V), 400), replace=False)      # rows for a quick look
    near = None
    if len(factors) > MAX_FACTORS:
        # too many columns to try every pair with every target: a target keeps the columns nearest to it in size
        sub = np.random.default_rng(3).choice(len(V), min(len(V), 2000), replace=False)
        near = np.nan_to_num(np.corrcoef(np.abs(np.nan_to_num(V[sub], posinf=0.0, neginf=0.0)).T))
    out = []
    for tgt in targets:
        facs = [c for c in factors if c != tgt]
        if near is not None and len(facs) > MAX_FACTORS:
            top = np.argsort(-np.abs(near[at[tgt], [at[c] for c in facs]]), kind="stable")[:MAX_FACTORS]
            facs = [facs[i] for i in sorted(top)]
        if len(facs) < 2:
            continue
        # the quick look: the products of every pair at once, then the share of rows each holds on
        I, J = np.triu_indices(len(facs), 1)
        Fq = V[q][:, [at[c] for c in facs]]
        XYq = Fq[:, I] * Fq[:, J]
        aq = V[q, at[tgt]][:, None]
        ok = ~np.isnan(aq) & ~np.isnan(XYq)
        nz = ok & (aq != 0) & (XYq != 0)
        ratio = aq / np.where(nz, XYq, 1.0)
        kq = _middle(ratio, nz & np.isfinite(ratio))
        share = (ok & _holds(aq, kq * XYq)).sum(axis=0) / np.maximum(ok.sum(axis=0), 1)
        a_all = V[:, at[tgt]]
        for p in np.nonzero(np.isfinite(kq) & (share >= QUICK_HOLD))[0]:
            x, y = facs[I[p]], facs[J[p]]
            xy = V[:, at[x]] * V[:, at[y]]
            rows = ~np.isnan(a_all) & ~np.isnan(xy)
            a, xy = a_all[rows], xy[rows]
            fit = _fit_k(a, xy)
            if fit is None:
                continue
            k, h = fit
            hold = float(h.mean())
            base = dict(type="product", a=tgt, parts=[x, y], k=k)
            if hold >= need:
                if _spread(a) >= SPREAD_MIN:
                    out.append(dict(base, when={}))
                continue
            if hold < GROUP_FROM:
                continue
            xv, yv = V[rows, at[x]], V[rows, at[y]]
            best = (0, [])
            for g in groupcols:
                if g not in gids:
                    gids[g] = pd.factorize(pool[g])[0]                      # -1 where empty
                gid, found, cover = gids[g][rows], [], 0
                vals = pool[g].to_numpy()[rows]
                ids, counts = np.unique(gid[gid >= 0], return_counts=True)
                for i, n in zip(ids, counts):
                    if n < GROUP_MIN * len(a):
                        continue
                    m = gid == i
                    # the guards again, inside the group: a factor that is one value there says nothing there
                    if (h[m].mean() >= need and _spread(a[m]) >= SPREAD_MIN
                            and _factor_ok(xv[m]) and _factor_ok(yv[m])):
                        found.append(dict(base, when={g: _plain(vals[int(np.argmax(m))])}))
                        cover += int(n)
                if cover > best[0]:
                    best = (cover, found)
            out += best[1]
    return out


def non_negatives(hist, pool, kinds_):
    """never negative, for a whole numeric column, and inside the groups of one code column for a column that does
    have negatives: groups with at least MIN_ROWS values in every past batch and not one of them negative."""
    nums = [c for c in pool.columns if kinds_.get(c) == "numeric"]
    out = [dict(type="non_negative", a=c, when={}) for c in nums]
    groupcols = [c for c in pool.columns if kinds_.get(c) == "code" and pool[c].nunique() <= GROUP_VALUES]
    for c in nums:
        if not any((_num(df[c]) < 0).any() for _, df in hist):
            continue
        best = (0, [])
        for g in groupcols:
            good, rows = None, {}
            for _, df in hist:
                s = pd.DataFrame({"g": df[g], "v": _num(df[c])}).dropna()
                st = s.groupby("g", observed=True)["v"].agg(["count", "min"])
                ok = set(st.index[(st["count"] >= MIN_ROWS) & (st["min"] >= 0)])
                good = ok if good is None else good & ok
                for v, n in st["count"].items():
                    rows[v] = rows.get(v, 0) + int(n)
                if not good:
                    break
            if not good:
                continue
            vals = [v for v in pd.unique(pd.concat([df[g] for _, df in hist]).dropna()) if v in good]
            cover = sum(rows[v] for v in vals)
            if cover > best[0]:
                best = (cover, [dict(type="non_negative", a=c, when={g: _plain(v)}) for v in vals])
        out += best[1]
    return out


def _lookup(hist, a, b):
    """The value of b that goes with each value of a, over all of history."""
    allh = pd.concat([df[[a, b]] for _, df in hist], ignore_index=True).dropna()
    cnt = allh.groupby([a, b], observed=True).size().reset_index(name="n").sort_values("n")
    top = cnt.drop_duplicates(a, keep="last")
    return [[_plain(x), _plain(y)] for x, y in zip(top[a], top[b])]


def mine(hist, refs, skip=(), overrides=None, add=(), min_hold=None):
    """hist: list of (day, DataFrame). Returns the rules that held in every history batch, each with its worst
    history violation rate (the frozen tolerance). skip: rule kinds to leave out. overrides: {column: kind}.
    add: experimental rule kinds to learn as well (EXPERIMENTAL); their rules come after all the others.
    min_hold: the share of rows a rule must have held on in every batch (None: 1 - MAX_RATE)."""
    # rounded: 1 - 0.8 is a hair under 0.2, and a rule that held on exactly 80% must be kept
    need, most = (1 - MAX_RATE, MAX_RATE) if min_hold is None else (min_hold, round(1 - min_hold, 12))
    cands = candidates(hist, refs, skip, overrides, need)
    if add:
        pool = pd.concat([df.sample(min(len(df), 3000), random_state=0) for _, df in hist], ignore_index=True)
        k = kinds(pool, overrides)
        if "product" in add:
            cands += products(pool, k, need)
        if "non_negative" in add:
            cands += non_negatives(hist, pool, k)
    kept = _held(cands, hist, refs, most)
    if "not_after_day" in add:                            # last: only for time columns with no batch_day rule kept
        same_day = {r["a"] for r in kept if r["type"] == "batch_day"}
        kept += _held([dict(type="not_after_day", a=c) for c, v in k.items() if v == "time" and c not in same_day],
                      hist, refs, most)
    return kept


def _held(cands, hist, refs, most):
    """The candidates broken on at most this share of rows in every history batch, each with its worst rate."""
    kept = []
    for idn in cands:
        if idn["type"] == "domain":
            idn["values"] = sorted(set(pd.concat([df[idn["a"]].dropna() for _, df in hist]).unique().tolist()))
        if idn["type"] == "determines":
            idn["pairs"] = _lookup(hist, idn["a"], idn["b"])
        rates = [rate(idn, df, day, refs) for day, df in hist]
        if max(rates) <= most:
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
    """-> list of (rule, rate, level, broken rows) for the rules broken in this batch. level: 'clear', 'slight',
    'small' (above its history, under the limit of a slight break) or 'note' (a rule that is a note by its kind)."""
    out = []
    for idn in ids:
        on, bad = broken_rows(idn, df, day, refs)
        r = _share(on, bad)
        lv = level(r, idn["hist_max"])
        if is_note(idn):
            lv = lv and "note"
        elif lv is None and r > idn["hist_max"]:
            lv = "small"
        if lv:
            out.append((idn, r, lv, bad))
    return out


def columns(idn):
    """The columns a rule reads."""
    cols = [idn.get("a")] + ([idn["b"]] if "b" in idn else []) + list(idn.get("parts", [])) + list(idn.get("when", {}))
    return [c for c in cols if c is not None]


def describe(idn):
    t = idn["type"]
    w = idn.get("when") or {}
    when = (" when " + ", ".join("%s=%s" % kv for kv in w.items())) if w else ""
    if t == "sum":
        return "%s = %s%s" % (idn["a"], " + ".join(idn["parts"]), when)
    if t == "product":
        k = "" if idn["k"] == 1 else "%.12g x " % idn["k"]
        return "%s = %s%s x %s%s" % (idn["a"], k, idn["parts"][0], idn["parts"][1], when)
    if t == "non_negative":
        return "%s never negative%s" % (idn["a"], when)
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
    if t == "constant":
        return "%s is always %.12g" % (idn["a"], idn["v"])
    if t == "not_after_day":
        return "date(%s) <= batch day" % idn["a"]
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
