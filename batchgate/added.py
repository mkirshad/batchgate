"""Checks beside the learned rules. Three are on by default; three are experimental and switched on by name.

On by default (leave one out with Gate.fit(..., skip=["resend_hash"])):

  completeness_all  the drift log also watches completeness of every column it did not watch before (text, dates,
                    keys), so a wide text column cannot be emptied unseen
  presence          each code value present in every usual past batch, with at least MIN_ROWS rows in most of them,
                    keeps a share of rows near its past minimum: below a third of it is a clear break; below the
                    minimum itself is only a note (never blocks: on real data a value just under its minimum is
                    ordinary), and at most MAX_NOTES notes are listed. In a batch so small that the value is due
                    under MIN_DUE rows at its usual share, its rows are few by chance, and the fall is a note too. A
                    rules file of 0.7.0 that holds presence also holds the list of absent_values under this name, and
                    keeps both lines and its verdicts (it holds no usual shares, so no batch is too small for it)
  resend_hash       today's rows, dates left out, already seen in the previous batch or in one past batch: a clear
                    break above a limit set from history. Pass the batch accepted before this one as
                    Gate.check(..., previous=...) to catch yesterday's file delivered again. A whole number hashes
                    the same whether it comes as an int or a float (one file holding all history gives floats as
                    soon as a cell is empty); rules files from 0.3 keep the hashing they were written with. Row hashes
                    are kept for the last KEEP past batches only

Experimental (off by default; Gate.fit(..., add=["absent_values"])). unit_signature helped on the datasets it was
built on; it and row_count have no result on unseen data yet:

  absent_values     the share of always-present code values absent today, against a limit found by leaving out each
                    past batch in turn (clearly above it is a clear break, a little above it a note). It also holds
                    the values too thin for presence, and that is its fault: on made-up data with values that have
                    only a few rows a day it blocked clean batches (up to 7 of 100), because a value present in every
                    past batch by luck then misses a day by luck. On five real data sets it added no false block
  unit_signature    a number column, or one group of it, whose deciles q10..q90 all moved by one common factor close
                    to a unit-conversion constant (never seen for that column or group in history): a clear break
                    naming the constant. "Close" is the larger of 3% and the column's (or group's) own largest decile
                    wobble in history; a column or group wobbling more than 25% is not watched, so it is blind where
                    values swing with the season
  row_count         the number of rows, against past batches of the same weekday (all past batches when that weekday
                    has fewer than MIN_WEEKDAY, or no day is given): far from the middle count is a clear break, just
                    outside what history saw a note

Prior work these build on is credited in the README. presence, absent_values and unit_signature learn from the usual
batches only (SMALL_BATCH); a value (presence) or group needs enough rows in most of them only (MOST), so one odd batch
does not blind them.
unit_signature's tolerance is the largest wobble in the usual batches: the 95th percentile was tried and gave false
alarms on seasonal change.
"""
import warnings

import numpy as np
import pandas as pd

from . import rules as R

DEFAULT = ("completeness_all", "presence", "resend_hash")           # on unless skipped
EXPERIMENTAL = ("absent_values", "unit_signature", "row_count")     # on only when asked for
NAMES = DEFAULT + EXPERIMENTAL

MIN_ROWS = 20          # presence: a value is watched only if it had at least this many rows in most past batches
MIN_DUE = 20           # presence: a fall blocks only in a batch where the value is due this many rows at its usual share
QS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
CONSTANTS = [10, 100, 1000, 2.54, 0.3048, 1.609344, 0.453592, 3.78541, 0.264172, 3.6, 60, 3600]
FACTORS = sorted(set(CONSTANTS + [1.0 / c for c in CONSTANTS]))
UNIT_TOL = 0.03        # unit_signature: smallest tolerance (deciles around one factor, the factor around a constant)
UNIT_MAX_WOBBLE = 0.25 # unit_signature: a column or group whose deciles wobble more than this in history is not watched
MIN_GROUP_ROWS = 30    # unit_signature: a group's deciles are compared only with at least this many values
MAX_GROUP_VALUES = 300 # unit_signature: group columns are code columns with 2 to this many values
SAMPLE = 1000          # resend_hash: row hashes kept per past batch
KEEP = 90              # resend_hash: hashes are kept for this many past batches, the last ones
SMALL_BATCH = 0.25     # presence, absent_values, unit_signature: past batches under this share of the median size are not learned from
MOST = 0.95            # presence, unit_signature: "most" of the usual batches
MAX_NOTES = 3          # presence: notes listed per batch; the rest are counted in one line
TOO_FEW = "; too few rows today to block"
MIN_WEEKDAY = 4        # row_count: a weekday is judged against its own past only with at least this many batches
MIN_STRETCH = 1.5      # row_count: a count within this many times the middle count is never far from it
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def pooled_kinds(hist, overrides=None):
    """Column kinds from a sample of every history batch (as the rule miner does), not from one batch.
    -> (kinds, pooled sample)"""
    pool = pd.concat([df.sample(min(len(df), 3000), random_state=0) for _, df in hist], ignore_index=True)
    return R.kinds(pool, overrides), pool


def usual(hist):
    """The history batches of ordinary size: a 30-row holiday batch teaches nothing about shares or deciles."""
    med = float(np.median([len(df) for _, df in hist])) if hist else 0.0
    return [(d, df) for d, df in hist if len(df) >= SMALL_BATCH * med]


def _key(v):
    return R.norm_key(v)


def _value_counts(s):
    """{key: rows} of a column. Two spellings of one value (N and "N ", 7 and "7") are counted together."""
    out = {}
    for k, cnt in s.value_counts(dropna=True).items():
        k = _key(k)
        out[k] = out.get(k, 0) + int(cnt)
    return out


def _clear(r, h):
    return r > max(3 * h, h + 0.01)


# ---------------------------------------------------------------- presence, absent_values
def fit_values(hist, codecols):
    """-> (what presence holds, what absent_values holds). presence keeps the three keys 0.7.0 wrote, so that 0.7.0
    reads the file; it held the list of absent_values too, which stays empty here. usual: each watched value's
    middle share of rows in the past batches, which says how many rows it is due in a batch of any size."""
    hist = usual(hist)
    nb = len(hist)
    counts = {}                                       # (col, key) -> list of (count, rows) per batch
    for i, (_, df) in enumerate(hist):
        n = len(df)
        for c in codecols:
            for k, cnt in _value_counts(df[c]).items():
                counts.setdefault((c, k), [None] * nb)[i] = (cnt, n)
    watch, usual_share, always, loo = [], [], [], np.zeros(nb)
    for (c, k), per in counts.items():
        missing = [i for i, x in enumerate(per) if x is None]
        if not missing:
            always.append([c, k])
            if sorted(x[0] for x in per)[int((1 - MOST) * nb)] >= MIN_ROWS:   # MIN_ROWS rows in most batches
                watch.append([c, k, min(x[0] / x[1] for x in per)])
                usual_share.append([c, k, float(np.median([x[0] / x[1] for x in per]))])
        elif len(missing) == 1:
            loo[missing[0]] += 1                      # present in every other past batch, absent from this one
    h = float(loo.max() / max(len(always), 1)) if nb else 0.0
    return dict(watch=watch, always=[], absent_hist=0.0, usual=usual_share), dict(always=always, absent_hist=h)


def check_presence(st, df):
    """The floor of each watched value; then the always-present values absent, when the list holds any (a rules file
    of 0.7.0, or absent_values)."""
    out, notes, n = [], [], max(len(df), 1)
    cols = {c for c, _, _ in st["watch"]} | {c for c, _ in st["always"]}
    vc = {c: _value_counts(df[c]) for c in cols if c in df.columns}
    due = {(c, k): u * n for c, k, u in st.get("usual", ())}       # rows due today; a rules file of 0.7.0 has none
    for c, k, lo in st["watch"]:
        if c not in vc:
            continue
        share = vc[c].get(k, 0) / n
        lv = "clear" if share < lo / 3 else ("note" if share < lo else None)
        small = lv == "clear" and due.get((c, k), MIN_DUE) < MIN_DUE      # so few rows are due that few is chance
        if lv:
            lv = "note" if small else lv
            (out if lv == "clear" else notes).append(
                ("%s=%s keeps at least %.2f%% of rows (today %.2f%%%s)" % (
                    c, k, 100 * lo, 100 * share, TOO_FEW if small else ""), share, lo, lv, "floor"))
    notes.sort(key=lambda t: t[1] / t[2])             # the largest fall first
    out += notes[:MAX_NOTES]
    if len(notes) > MAX_NOTES:
        out.append(("%d more values a little under their past minimum share" % (len(notes) - MAX_NOTES),
                    0.0, 0.0, "note", "floor"))
    if st["always"]:
        absent = [ck for ck in st["always"] if ck[0] in vc and ck[1] not in vc[ck[0]]]
        r = len(absent) / len(st["always"])
        lv = R.level(r, st["absent_hist"])
        lv = "note" if lv == "slight" else lv         # like a thinned value: only a clear break may block
        if lv:
            names = ", ".join("%s=%s" % tuple(a) for a in absent[:5]) + (" ..." if len(absent) > 5 else "")
            out.append(("always-present values absent: %d of %d (%s)" % (len(absent), len(st["always"]), names),
                        r, st["absent_hist"], lv, "rate"))
    return out


def check_absent_values(st, df):
    return check_presence(dict(st, watch=[]), df)


# ---------------------------------------------------------------- unit_signature
def _logratios(q, ref):
    q, ref = np.asarray(q, dtype=float), np.asarray(ref, dtype=float)
    ok = np.isfinite(q) & np.isfinite(ref) & (q > 0) & (ref > 0)
    return np.log(q[ok] / ref[ok]) if ok.sum() >= 5 else None


def _signature(q, ref, tau=np.log(1 + UNIT_TOL)):
    """The conversion constant all deciles moved by, or None. tau: tolerance in log units."""
    lr = _logratios(q, ref)
    if lr is None:
        return None
    f = float(np.median(lr))
    if not np.all(np.abs(lr - f) <= tau):
        return None
    best = min(FACTORS, key=lambda c: abs(f - np.log(c)))        # the nearest constant, not the first in range
    return best if abs(f - np.log(best)) <= tau else None


def _calibrate(Q, ref):
    """-> (tau, constants seen in history) for one column or group, or None if it wobbles too much to watch."""
    wob = [np.abs(lr).max() for lr in (_logratios(q, ref) for q in Q) if lr is not None and len(lr)]
    # the WORST batch, not most: with the 95th percentile, groups that swing with the season were watched with a
    # wide tolerance and a summer rise of 1.6 times was named a unit change (grid, 15 false alarms, 6 Dec re-run)
    tau = max(np.log(1 + UNIT_TOL), max(wob) if wob else 0.0)
    if tau > np.log(1 + UNIT_MAX_WOBBLE):
        return None
    return float(tau), sorted({s for s in (_signature(q, ref, tau) for q in Q) if s})


def _group_deciles(df, g, nums):
    """-> {(key, num): (count, [9 deciles])} for one group column."""
    gb = df[[g] + nums].groupby(g, observed=True)
    cnt, qs = gb[nums].count(), gb[nums].quantile(QS)
    keys, out = [_key(k) for k in cnt.index], {}
    for c in nums:
        Q = qs[c].unstack(level=-1).reindex(cnt.index).to_numpy(dtype=float)      # groups x 9 deciles
        n = cnt[c].to_numpy()
        for i in np.nonzero(n >= MIN_GROUP_ROWS)[0]:
            out[(keys[i], c)] = (int(n[i]), Q[i])
    return out


def fit_unit(hist, nums, groups):
    hist = usual(hist)
    whole = {}
    for c in nums:
        Q = np.array([df[c].quantile(QS).to_numpy(dtype=float) for _, df in hist])
        ref = np.nanmedian(Q, axis=0)
        cal = _calibrate(Q, ref)
        if cal:
            whole[c] = dict(ref=ref.tolist(), tau=cal[0], off=cal[1])
    grp = []
    for g in groups:
        per = [_group_deciles(df, g, nums) for _, df in hist]
        seen = {}
        for p in per:
            for kc in p:
                seen[kc] = seen.get(kc, 0) + 1
        for kc in sorted(kc for kc, n in seen.items() if n >= MOST * len(per)):   # enough values in most batches
            Q = np.array([p[kc][1] for p in per if kc in p])
            ref = np.nanmedian(Q, axis=0)
            cal = _calibrate(Q, ref)
            if cal:
                grp.append([g, kc[0], kc[1], ref.tolist(), cal[0], cal[1]])
    return dict(whole=whole, groups=grp)


def check_unit(st, df):
    out = []
    for c, w in st["whole"].items():
        if c in df.columns and pd.api.types.is_numeric_dtype(df[c]):
            s = _signature(df[c].quantile(QS).to_numpy(dtype=float), w["ref"], w["tau"])
            if s and s not in w["off"]:
                out.append(("%s scaled by %g (a unit change?)" % (c, s), 1.0, 0.0, "clear", "rule"))
    by = {}
    for g, k, c, ref, tau, off in st["groups"]:
        by.setdefault(g, []).append((k, c, ref, tau, off))
    for g, items in by.items():
        nums = sorted({c for _, c, _, _, _ in items if c in df.columns and pd.api.types.is_numeric_dtype(df[c])})
        if g not in df.columns or not nums:
            continue
        today = _group_deciles(df, g, nums)
        for k, c, ref, tau, off in items:
            if (k, c) in today:
                s = _signature(today[(k, c)][1], ref, tau)
                if s and s not in off:
                    out.append(("%s scaled by %g where %s=%s (a unit change?)" % (c, s, g, k), 1.0, 0.0, "clear", "rule"))
    return out


# ---------------------------------------------------------------- resend_hash
FORM = 2               # resend_hash: how rows are hashed (1 = 0.3, stored without a mark; 2 = whole numbers in one form)
_NAN = int(pd.util.hash_array(np.array([np.nan]))[0])         # the hash of an empty cell, whatever the column's type


def _value_hashes(s):
    """One hash per value. 7, 7.0 and True-as-1 hash alike; ids above 2**53 are hashed as the ints they are; an empty
    cell hashes alike in every type."""
    if pd.api.types.is_bool_dtype(s) or pd.api.types.is_integer_dtype(s):
        h = pd.util.hash_array(s.to_numpy(dtype="int64", na_value=0))
    elif pd.api.types.is_float_dtype(s):
        x = s.to_numpy(dtype="float64", na_value=np.nan)
        h = pd.util.hash_array(x)
        with np.errstate(invalid="ignore"):
            whole = np.isfinite(x) & (np.floor(x) == x) & (np.abs(x) <= 2.0 ** 53)
        if whole.any():
            h[whole] = pd.util.hash_array(x[whole].astype("int64"))
    else:
        h = pd.util.hash_array(s.astype(object).to_numpy())
    h = np.asarray(h, dtype=np.uint64).copy()
    h[s.isna().to_numpy()] = _NAN
    return h


def _hashes(df, cols, form=1):
    if not cols:
        return np.array([], dtype=np.uint64)
    if form == 1:                                               # as 0.3 hashed, for the rules files it wrote
        return np.unique(pd.util.hash_pandas_object(df[cols], index=False).to_numpy(dtype=np.uint64))
    parts = pd.DataFrame({i: _value_hashes(df[c]) for i, c in enumerate(cols)})
    return np.unique(pd.util.hash_pandas_object(parts, index=False).to_numpy(dtype=np.uint64))


def _pack(h):
    """Row hashes as one hex string (16 characters each), so a rules file stays a few lines per past batch."""
    return np.asarray(h, dtype=">u8").tobytes().hex()


def _unpack(s):
    return np.frombuffer(bytes.fromhex(s), dtype=">u8").astype(np.uint64)


def text_dates(df):
    """Text columns that plainly hold dates (2024-04-01, 04/01/2024 10:00 ...): resend_hash cannot leave these out."""
    out = []
    for c in df.columns:
        if R.is_text(df[c]):
            s = df[c].dropna().astype(str).head(200)
            if len(s) and (s.str.len() >= 8).all() and s.str.contains(r"\d[-/]\d").all():
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    if pd.to_datetime(s, errors="coerce").notna().mean() >= 0.95:
                        out.append(c)
    return out


def fit_resend(hist, cols):
    if not cols:                                                # only date columns: nothing to tell a row by
        return None
    H = [_hashes(df, cols, FORM) for _, df in hist]
    rng = np.random.default_rng(0)
    samples = [np.sort(h if len(h) <= SAMPLE else rng.choice(h, SAMPLE, replace=False)) for h in H]
    worst = 0.0
    for i, h in enumerate(H):
        if i and len(h):
            worst = max(worst, float(np.isin(h, H[i - 1]).mean()))
        for j, s in enumerate(samples):
            if j != i and len(s):
                worst = max(worst, float(np.isin(s, h).mean()))
    if 3 * worst >= 1:
        warnings.warn("resend_hash is off for this data: up to %.0f%% of a batch's rows (dates left out) already "
                      "repeat between past batches, so a re-sent batch cannot be told apart" % (100 * worst),
                      UserWarning, stacklevel=3)
        return None
    st = dict(cols=list(cols), limit=worst, samples=[_pack(s) for s in samples[-KEEP:]], form=FORM)
    if len(samples) > KEEP:
        st["first"] = len(samples) - KEEP                       # how many earlier batches were let go
    return st


def check_resend(st, df, previous=None):
    if not st["cols"] or any(c not in df.columns for c in st["cols"]) or not len(df):
        return []
    form = st.get("form", 1)
    h = _hashes(df, st["cols"], form)
    share, where = 0.0, ""
    if previous is not None and len(previous) and all(c in previous.columns for c in st["cols"]):
        share, where = float(np.isin(h, _hashes(previous, st["cols"], form)).mean()), "the previous batch"
    for j, s in enumerate(st["samples"]):
        if len(s):
            x = float(np.isin(_unpack(s) if isinstance(s, str) else np.asarray(s, dtype=np.uint64), h).mean())
            if x > share:
                share, where = x, "past batch %d" % (st.get("first", 0) + j + 1)
    if _clear(share, st["limit"]):
        return [("%.0f%% of rows already seen in %s (dates left out)" % (100 * share, where),
                 share, st["limit"], "clear", "rule")]
    return []


# ---------------------------------------------------------------- row_count
def _count_set(counts):
    """What the row counts of some past batches say: the middle, the range, and how far from the middle is far (a
    quarter beyond the furthest any batch was from the middle of the others, and at least MIN_STRETCH times)."""
    c = np.array(counts, dtype=float)
    others = [float(np.median(np.delete(c, i))) for i in range(len(c))]
    furthest = max(max(x / m, m / x) for x, m in zip(c, others))
    return dict(n=len(c), median=float(np.median(c)), min=int(c.min()), max=int(c.max()),
                stretch=float(max(MIN_STRETCH, 1.25 * furthest)))


def fit_row_count(hist):
    days = {}
    for d, df in hist:
        if d is not None:
            days.setdefault(d.weekday(), []).append(len(df))
    return dict(all=_count_set([len(df) for _, df in hist]),
                weekday={str(w): _count_set(days[w]) for w in sorted(days) if len(days[w]) >= MIN_WEEKDAY})


def check_row_count(st, n, day=None):
    own = st["weekday"].get(str(day.weekday())) if day is not None else None
    w, name = own or st["all"], WEEKDAYS[day.weekday()] if own else None
    usual_for, past = ("than usual for a %s" % name, name) if own else ("than usual", "batch")
    share, low, high = n / w["median"], 1 / w["stretch"], w["stretch"]
    if n < w["median"] / w["stretch"]:
        lv, said, floor = "clear", "far fewer " + usual_for, True
    elif n > w["median"] * w["stretch"]:
        lv, said, floor = "clear", "far more " + usual_for, False
    elif n < w["min"]:
        lv, said, floor = "note", "fewer rows than any past " + past, True
    elif n > w["max"]:
        lv, said, floor = "note", "more rows than any past " + past, False
    else:
        return []
    return [("rows: {:,}, {} (history {:,} to {:,})".format(n, said, w["min"], w["max"]),
             share, low if floor else high, lv, "floor" if floor else "rate")]
