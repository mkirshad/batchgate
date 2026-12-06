"""Round 2 candidate checks (off by default): completeness_all, presence, unit_signature, resend_hash.
Written before the checks themselves (TEST-PLAN-ROUND-2.md)."""
import numpy as np
import pandas as pd
import pytest

from batchgate import Gate
from test_gate import REFS, DAY, batch, check

ALL = ("completeness_all", "presence", "unit_signature", "resend_hash")


def wide(day=DAY, n=2000, seed=0):
    """The invoice batch plus a wide free-text column (almost every value different, about 3% empty) and a weight
    in kilograms that no rule reads."""
    df = batch(day, n=n, seed=seed)
    rng = np.random.default_rng(seed + 7)
    note = pd.Series(["note %d-%d" % (seed, i) for i in range(n)], dtype=object)
    note[rng.random(n) < 0.03] = None          # too often empty for a not_null rule
    df["note"] = note
    df["weight_kg"] = rng.gamma(3.0, 2.0, n).round(3)
    return df


def whist():
    return [(d, wide(d, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]


@pytest.fixture(scope="module")
def base():
    return Gate.fit(whist(), refs=REFS)


@pytest.fixture(scope="module")
def full():
    return Gate.fit(whist(), refs=REFS, add=ALL)


def sources(v):
    return {b.source for b in v.breaks}


def test_off_by_default_is_0_2_0(base):
    assert base.added == {} and "added" not in base.to_dict()


def test_unknown_switch_is_refused():
    with pytest.raises(ValueError):
        Gate.fit(whist(), refs=REFS, add=["no_such_check"])


def test_clean_batches_pass_with_everything_on(full):
    for i in range(20):
        prev = wide(seed=99 + i)
        v = full.check(wide(seed=100 + i), pd.Timestamp(DAY), REFS, previous=prev)
        assert not v.block, str(v)


def test_completeness_all_catches_an_emptied_text_column(base, full):
    df = wide(seed=200)
    df["note"] = None
    assert not check(base, df).block                      # the 0.2.0 gap: a wide text column is not watched
    v = check(full, df)
    assert v.block and "note.complete" in v.drift_metric


def test_presence_catches_a_dropped_group(base, full):
    df = wide(seed=201)
    df = df[df.channel != "web"].reset_index(drop=True)
    v = check(full, df)
    assert v.block and "presence" in sources(v)
    assert any("channel=web" in b.rule and b.level == "clear" for b in v.breaks), str(v)


def test_presence_thinned_group_is_only_a_note(full):
    df = wide(seed=202)
    web = df.index[df.channel == "web"]
    df = df.drop(web[: int(0.5 * len(web))]).reset_index(drop=True)
    v = check(full, df)
    assert any("channel=web" in b.rule and b.level == "note" for b in v.breaks), str(v)
    assert not any(b.source == "presence" and b.level in ("clear", "slight") for b in v.breaks)


def test_unit_signature_names_the_constant(full):
    df = wide(seed=203)
    df["weight_kg"] = df["weight_kg"] / 0.453592          # sent in pounds
    v = check(full, df)
    assert v.block and any(b.source == "unit_signature" and "weight_kg" in b.rule and "2.20462" in b.rule
                           for b in v.breaks), str(v)


def test_unit_signature_in_one_group(full):
    df = wide(seed=204)
    m = df.channel == "web"
    df.loc[m, "weight_kg"] = df.loc[m, "weight_kg"] * 1000.0
    v = check(full, df)
    assert v.block and any(b.source == "unit_signature" and "channel=web" in b.rule and "1000" in b.rule
                           for b in v.breaks), str(v)


def test_resend_of_yesterday_with_new_dates(base, full):
    prev = wide("2024-02-09", seed=205)
    again = prev.copy()
    again["invoice_time"] = again["invoice_time"] + pd.Timedelta(days=1)
    assert not base.check(again, pd.Timestamp(DAY), REFS, previous=prev).block     # the 0.2.0 gap
    v = full.check(again, pd.Timestamp(DAY), REFS, previous=prev)
    assert v.block and "resend_hash" in sources(v), str(v)


def test_resend_of_a_history_batch_without_previous(full):
    old = whist()[12][1].copy()
    old["invoice_time"] = pd.Timestamp(DAY) + (old["invoice_time"] - old["invoice_time"].dt.normalize())
    v = check(full, old)
    assert v.block and "resend_hash" in sources(v), str(v)


def test_each_break_says_which_check_raised_it(full):
    df = wide(seed=206)
    df["tax"] = 0.0
    v = check(full, df)
    # presence may add slight breaks on ordinary data (a store just under its past minimum); the clear ones are rules
    assert v.block and {b.source for b in v.breaks if b.level == "clear"} == {"rule"}
    assert any(b.source == "rule" and b.rule.startswith("total =") for b in v.breaks)


def test_save_and_load_keep_the_added_checks(full, tmp_path):
    p = tmp_path / "gate.json"
    full.save(p)
    g2 = Gate.load(p)
    assert sorted(g2.added) == sorted(ALL)
    df = wide(seed=207)
    df = df[df.channel != "web"].reset_index(drop=True)
    df["weight_kg"] = df["weight_kg"] * 1000.0
    a, b = check(full, df), check(g2, df)
    assert a.block == b.block and [x.rule for x in a.breaks] == [x.rule for x in b.breaks]


# ---- after the round 2 review (6 Dec 2026): four defects ----
def test_completeness_all_adds_completeness_only():
    g = Gate.fit(whist(), refs=REFS, add=["completeness_all"])
    assert not [m for m in g.drift.mu.index if m.endswith(".distinct_share")]
    assert "note.complete" in g.drift.mu.index and "invoice_time.complete" in g.drift.mu.index


def test_column_kinds_for_the_added_checks_come_from_all_of_history():
    from batchgate.added import pooled_kinds
    for tiny in (0, -1):                                     # a tiny first or last batch must not decide the kinds
        h = whist()
        h[tiny] = (h[tiny][0], h[tiny][1].head(15))
        k, _ = pooled_kinds(h)
        assert k["order_id"] == "other" and k["note"] == "other" and k["channel"] == "code" and k["weight_kg"] == "numeric"


def test_one_tiny_history_batch_does_not_blind_presence_or_units():
    h = whist()
    h[0] = (h[0][0], h[0][1].head(12))                       # a 12-row holiday
    g = Gate.fit(h, refs=REFS, add=["presence", "unit_signature"])
    df = wide(seed=301)
    gone = df[df.channel != "web"].reset_index(drop=True)
    assert any("channel=web" in b.rule and b.level == "clear" for b in check(g, gone).breaks)
    df = wide(seed=302)
    df["weight_kg"] = df["weight_kg"] * 1000.0
    assert any(b.source == "unit_signature" and "weight_kg" in b.rule for b in check(g, df).breaks)


def test_one_thin_day_for_a_value_does_not_unwatch_it():
    h = whist()
    d, df = h[10]
    web = df.index[df.channel == "web"]
    h[10] = (d, df.drop(web[5:]).reset_index(drop=True))     # only 5 web rows that day
    g = Gate.fit(h, refs=REFS, add=["presence", "unit_signature"])
    df = wide(seed=303)
    gone = df[df.channel != "web"].reset_index(drop=True)
    assert any("channel=web" in b.rule and b.level == "clear" for b in check(g, gone).breaks)
    df = wide(seed=304)
    m = df.channel == "web"
    df.loc[m, "weight_kg"] = df.loc[m, "weight_kg"] * 1000.0
    assert any(b.source == "unit_signature" and "channel=web" in b.rule for b in check(g, df).breaks)


def test_unit_signature_names_the_nearest_constant():
    from batchgate.added import _signature
    ref = np.arange(1.0, 10.0)
    assert _signature(ref * 3.78541, ref, tau=0.2) == 3.78541
    assert _signature(ref * 3.6, ref, tau=0.2) == 3.6
    assert _signature(ref * 2.54, ref, tau=0.2) == 2.54


def test_resend_hash_warns_when_it_cannot_work():
    as_text = [(d, df.assign(invoice_time=df.invoice_time.astype(str))) for d, df in whist()]
    with pytest.warns(UserWarning, match="no date column"):
        Gate.fit(as_text, refs=REFS, add=["resend_hash"])
    same = [(d, wide(d, seed=1)) for d in pd.date_range("2024-01-01", periods=6)]
    with pytest.warns(UserWarning, match="cannot fire"):
        Gate.fit(same, refs=REFS, add=["resend_hash"])
