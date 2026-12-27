"""The checks beside the rules: completeness_all and resend_hash (on by default), presence and unit_signature
(experimental, on when asked for)."""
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
    return Gate.fit(whist(), refs=REFS, skip=["completeness_all", "presence", "resend_hash"])     # rules and drift log only


@pytest.fixture(scope="module")
def default():
    return Gate.fit(whist(), refs=REFS)


@pytest.fixture(scope="module")
def full():
    return Gate.fit(whist(), refs=REFS, add=ALL)


def sources(v):
    return {b.source for b in v.breaks}


def test_default_has_the_proven_checks_and_they_can_be_skipped(base, default):
    # two checks until 0.7.0; presence is the third since 0.8.0
    assert sorted(default.added) == ["completeness_all", "presence", "resend_hash"] and default.to_dict()["format"] == 5
    assert base.added == {} and "added" not in base.to_dict() and base.to_dict()["format"] == 5    # 3 and 2 until 0.6.0
    one = Gate.fit(whist(), refs=REFS, skip=["resend_hash", "presence", "order"])
    assert sorted(one.added) == ["completeness_all"] and not [r for r in one.rules if r["type"] == "order"]


def test_default_gate_catches_a_resend_and_an_emptied_text_column(default):
    prev = wide("2024-02-09", seed=205)
    again = prev.copy()
    again["invoice_time"] = again["invoice_time"] + pd.Timedelta(days=1)
    v = default.check(again, pd.Timestamp(DAY), REFS, previous=prev)
    assert v.block and "resend_hash" in sources(v), str(v)
    df = wide(seed=200)
    df["note"] = None
    v = check(default, df)
    assert v.block and "note.complete" in v.drift_metric
    for i in range(10):
        assert not default.check(wide(seed=300 + i), pd.Timestamp(DAY), REFS, previous=wide(seed=299 + i)).block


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
    with pytest.warns(UserWarning, match="invoice_time hold dates as text"):
        Gate.fit(as_text, refs=REFS)
    same = [(d, wide(d, seed=1)) for d in pd.date_range("2024-01-01", periods=6)]
    with pytest.warns(UserWarning, match="resend_hash is off for this data"):
        g = Gate.fit(same, refs=REFS)
    assert "resend_hash" not in g.added                  # nothing stored for a check that cannot fire


def test_no_warning_on_ordinary_history(recwarn):
    Gate.fit(whist(), refs=REFS)
    assert not [w for w in recwarn if "resend_hash" in str(w.message)]


def test_the_drift_log_reads_column_kinds_from_all_of_history():
    h = whist()
    tiny = h[0][1].head(12).copy()                       # in 12 rows the free-text note looks like a small code column
    g = Gate.fit([(h[0][0], tiny)] + h[1:], refs=REFS)
    assert "note" not in g.drift.cols and "note.complete" in g.drift.mu.index
    assert "weight_kg.mean" in g.drift.mu.index


def test_presence_lists_a_few_notes_and_counts_the_rest():
    from batchgate.added import MAX_NOTES, check_presence
    st = dict(watch=[["c", str(i), 0.05] for i in range(10)], always=[], absent_hist=0.0)
    df = pd.DataFrame({"c": [str(i) for i in range(10)] * 40 + ["x"] * 600})    # each watched value: 4% of rows
    out = check_presence(st, df)
    assert [o[3] for o in out] == ["note"] * (MAX_NOTES + 1) and out[-1][0].startswith("%d more values" % (10 - MAX_NOTES))


def test_row_hashes_are_stored_compactly(default, tmp_path):
    from batchgate.added import SAMPLE, _pack, _unpack
    h = np.array([0, 1, 2**63, 2**64 - 1], dtype=np.uint64)
    assert (_unpack(_pack(h)) == h).all()
    samples = default.added["resend_hash"]["samples"]
    assert all(isinstance(x, str) and len(x) <= 16 * SAMPLE for x in samples)
    default.save(tmp_path / "rules.json")
    again = Gate.load(tmp_path / "rules.json")
    old = whist()[12][1].copy()
    old["invoice_time"] = pd.Timestamp(DAY) + (old["invoice_time"] - old["invoice_time"].dt.normalize())
    assert again.check(old, pd.Timestamp(DAY), REFS).block


def test_a_rules_file_from_0_2_still_loads(base, tmp_path):
    base.save(tmp_path / "old.json")                     # format 2: no checks beside the rules
    g = Gate.load(tmp_path / "old.json")
    assert g.added == {} and not check(g, wide(seed=400)).block


def test_cli_add_skip_and_previous(tmp_path, capsys):
    from batchgate.cli import main
    files = []
    for i, d in enumerate(pd.date_range("2024-01-01", periods=8)):
        f = tmp_path / ("h%d.csv" % i)
        wide(d, seed=i).to_csv(f, index=False)
        files.append(str(f))
    ref = tmp_path / "stores.csv"
    pd.DataFrame({"store_id": sorted(REFS["stores"])}).to_csv(ref, index=False)
    rules = str(tmp_path / "rules.json")
    assert main(["fit"] + files + ["-o", rules, "--ref", "stores=%s:store_id" % ref, "--add", "presence", "--skip", "order"]) == 0
    assert sorted(Gate.load(rules).added) == ["completeness_all", "presence", "resend_hash"]
    y, t = tmp_path / "yesterday.csv", tmp_path / "today.csv"
    prev = wide("2024-02-09", seed=205)
    prev.to_csv(y, index=False)
    again = prev.copy()
    again["invoice_time"] = again["invoice_time"] + pd.Timedelta(days=1)
    again.to_csv(t, index=False)
    code = main(["check", str(t), "-r", rules, "--ref", "stores=%s:store_id" % ref, "--previous", str(y)])
    assert code == 1 and "already seen in the previous batch" in capsys.readouterr().out


def test_a_few_absent_values_are_a_note_and_many_are_a_clear_break():
    from batchgate.added import check_presence
    st = dict(watch=[], always=[["c", str(i)] for i in range(100)], absent_hist=0.02)
    few = pd.DataFrame({"c": [str(i) for i in range(96)]})           # 4 of 100 absent: a little above the past 2%
    many = pd.DataFrame({"c": [str(i) for i in range(60)]})          # 40 of 100 absent
    assert [o[3] for o in check_presence(st, few)] == ["note"]
    assert [o[3] for o in check_presence(st, many)] == ["clear"]
