"""0.8.0: presence is on by default, with one of its two lines and a rule for small batches.

presence had two lines up to 0.7.0. The floor ("store=117 keeps at least 1.10% of rows") is what a new fit now
switches on unasked, under the name presence. The other line ("always-present values absent: 1 of 49") blocked clean
batches of made-up data, where a value with a few rows a day misses a day by chance: it stays experimental under a
name of its own, absent_values. A rules file of 0.7.0 that holds presence keeps both lines and its verdicts.

The floor had a fault of its own: in a batch far smaller than the past ones a store is due a handful of rows and has
none by chance. A value blocks only in a batch where it is due 20 rows at its usual share.

One value can be let go without a new fit (Gate.drop_value, `batchgate drop --value`), and `batchgate show` says
what is held.
"""
import importlib.util
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from batchgate import Gate
from batchgate import added as A
from batchgate import cli as C
from batchgate import rules as R
from test_060 import COMPAT, COMPAT_DAY, COMPAT_REFS, ask, compat_cases, run, same_verdict
from test_gate import DAY, REFS, STORES, batch, history

ABSENT = "always-present values absent"
THIN = 125              # the one store of the test history with too few rows a day for the floor to hold it


def make():
    """tests/data/compat/make.py: the history and the cases the stored rules files were written from."""
    spec = importlib.util.spec_from_file_location("compat_make", COMPAT / "make.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def stored(name):
    return json.loads((COMPAT / name).read_text(encoding="utf-8"))


def stored_at(path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    d.pop("fitted")
    return d


def said_by(v, source, level=None):
    return [b for b in v.breaks if b.source == source and (level is None or b.level == level)]


def without_store(n, seed=78):
    d = batch(seed=seed)
    return d[d.store != n].reset_index(drop=True)


@pytest.fixture(scope="module")
def gate():
    return Gate.fit(history(), refs=REFS)


@pytest.fixture(scope="module")
def plain():
    return Gate.fit(history(), refs=REFS, skip=["presence"])


@pytest.fixture(scope="module")
def both():
    return Gate.fit(history(), refs=REFS, add=["absent_values"])


@pytest.fixture
def held(gate, tmp_path):
    """The default gate as a rules file, and a fresh gate loaded from it (so a test may change it)."""
    path = tmp_path / "rules.json"
    gate.save(path)
    return path, Gate.load(path)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """History, a good batch, one that lost a store and one that lost the thin store, the stores table, and frozen
    rules: the default ones and ones with absent_values added."""
    d = tmp_path_factory.mktemp("presence")
    pd.concat([df for _, df in history()]).to_csv(d / "hist.csv", index=False)
    pd.DataFrame({"id": STORES}).to_csv(d / "stores.csv", index=False)
    batch(seed=99).to_csv(d / "good.csv", index=False)
    without_store(117).to_csv(d / "lost.csv", index=False)
    without_store(THIN).to_csv(d / "thin.csv", index=False)
    ref = "stores=%s:id" % (d / "stores.csv")
    fit = ["fit", str(d / "hist.csv"), "--split-by", "invoice_time", "--ref", ref, "-o"]
    assert run(fit + [str(d / "rules.json")]) == 0
    assert run(fit + [str(d / "both.json"), "--add", "absent_values"]) == 0
    return {"dir": d, "ref": ref, "fit": fit, "rules": str(d / "rules.json"), "both": str(d / "both.json"),
            "good": str(d / "good.csv"), "lost": str(d / "lost.csv"), "thin": str(d / "thin.csv"),
            "tail": ["--ref", ref, "--day", DAY]}


# ================================================================ what is on unasked, and what is not

def test_the_names_of_the_checks_beside_the_rules():
    assert A.DEFAULT == ("completeness_all", "presence", "resend_hash")
    assert A.EXPERIMENTAL == ("absent_values", "unit_signature", "row_count")
    assert sorted(A.NAMES) == sorted(A.DEFAULT + A.EXPERIMENTAL)


def test_a_new_fit_holds_presence_and_blocks_a_batch_that_lost_a_store(gate, plain):
    assert "presence" in gate.added and "presence" not in plain.added
    assert "absent_values" not in gate.added and "absent_values" not in plain.added
    assert gate.to_dict()["format"] == 5
    lost = without_store(117)
    v = gate.check(lost, DAY, REFS)
    (told,) = said_by(v, "presence", "clear")
    assert v.block and told.rule.startswith("store=117 keeps at least") and told.floor, str(v)
    assert not plain.check(lost, DAY, REFS).block                  # what every version up to 0.7.0 said unasked
    assert not said_by(plain.check(lost, DAY, REFS), "presence")


def test_the_default_holds_the_floor_only_in_the_form_0_7_0_reads(gate):
    """The three keys 0.7.0 wrote, so that 0.7.0 reads the file; the list of the other line is empty. The usual
    shares are a key of their own, which 0.7.0 does not look at."""
    p = gate.added["presence"]
    assert list(p) == ["watch", "always", "absent_hist", "usual"]
    assert p["always"] == [] and p["absent_hist"] == 0
    assert len(p["watch"]) == 68 and ["store", str(THIN)] not in [w[:2] for w in p["watch"]]
    assert all(len(w) == 3 and 0 < w[2] < 1 for w in p["watch"])


def test_clean_batches_pass_with_presence_on(gate):
    for seed in range(300, 330):
        v = gate.check(batch(seed=seed), DAY, REFS)
        assert not v.block and not said_by(v, "presence", "clear"), str(v)


def test_a_value_with_few_rows_a_day_missing_by_chance_does_not_block_unasked():
    """250 rows over 60 stores: about four rows a store, and on most days a store or two sends nothing. The line that
    counts absent values is not on unasked, and the floor holds no value this thin."""
    thin = [(d, batch(d, n=250, seed=i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    g = Gate.fit(thin, refs=REFS)
    assert not [w for w in g.added["presence"]["watch"] if w[0] == "store"]
    missing = 0
    for seed in range(400, 460):
        df = batch(n=250, seed=seed)
        missing += df.store.nunique() < len(STORES)
        v = g.check(df, DAY, REFS)
        assert not said_by(v, "presence", "clear") and not [b for b in v.breaks if ABSENT in b.rule], str(v)
    assert missing >= 20                                            # the data does do what the test is about


# ================================================================ a batch far smaller than history

TOO_FEW = "too few rows today to block"


def test_presence_blocks_only_in_a_batch_where_the_value_is_due_twenty_rows():
    """A value with a usual share of 14% is due 19.6 rows in a batch of 140: to have none is still chance among
    many values. From 143 rows on it is due 20, and falling under a third of its smallest past share blocks."""
    assert A.MIN_DUE == 20
    held = {"watch": [["store", "1", 0.10]], "always": [], "absent_hist": 0.0, "usual": [["store", "1", 0.14]]}
    (small,) = A.check_presence(held, pd.DataFrame({"store": [2] * 140}))
    assert small[3] == "note" and small[0] == "store=1 keeps at least 10.00%% of rows (today 0.00%%; %s)" % TOO_FEW
    (large,) = A.check_presence(held, pd.DataFrame({"store": [2] * 150}))
    assert large[3] == "clear" and large[0] == "store=1 keeps at least 10.00% of rows (today 0.00%)"
    (thin,) = A.check_presence(held, pd.DataFrame({"store": [1] * 5 + [2] * 155}))      # 3.1%: under a third of 10%
    assert thin[3] == "clear" and TOO_FEW not in thin[0]
    (under,) = A.check_presence(held, pd.DataFrame({"store": [1] * 9 + [2] * 131}))     # 6.4%: under the floor only
    assert under[3] == "note" and TOO_FEW not in under[0]


def test_a_value_whose_floor_comes_from_one_thin_day_still_blocks_when_it_is_gone():
    """Web orders are a third of the rows, and on one past day there were five of them: the smallest past share is
    0.4%. It is the usual share that says how many rows are due today, so 300 rows without one web order block."""
    held = {"watch": [["channel", "web", 0.004]], "always": [], "absent_hist": 0.0,
            "usual": [["channel", "web", 0.33]]}
    (gone,) = A.check_presence(held, pd.DataFrame({"channel": ["shop"] * 300}))
    assert gone[3] == "clear" and TOO_FEW not in gone[0]


def test_a_new_fit_holds_the_usual_share_of_each_value_it_watches(gate):
    st = gate.added["presence"]
    assert [x[:2] for x in st["usual"]] == [x[:2] for x in st["watch"]]
    for (c, k, lo), (_, _, usual) in zip(st["watch"], st["usual"]):
        assert lo <= usual <= 1.0, (c, k)
    shares = dict(((c, k), u) for c, k, u in st["usual"])
    assert 0.2 < shares[("region", "N")] < 0.3 and 0.012 < shares[("store", "117")] < 0.022


@pytest.mark.parametrize("rows", [100, 300, 600])
def test_a_clean_batch_far_smaller_than_history_is_not_blocked_by_presence(rows):
    """History has 2,000 rows a day and 60 stores. In 300 rows a store is due 5 and many have none, by chance. With
    the rules alone deciding (drift would stop so small a batch for its size), presence must not block it."""
    g = Gate.fit(history(), refs=REFS, drift_block=None)
    for seed in range(12):
        v = g.check(batch(n=rows, seed=300 + seed), DAY, REFS)
        assert not v.block, (rows, seed, v.reasons)
        assert not said_by(v, "presence", "clear")
    assert any(TOO_FEW in b.rule for b in said_by(v, "presence", "note")) or rows == 600


def test_a_small_batch_that_lost_a_region_is_still_blocked():
    """A region holds a quarter of the rows: in 300 rows it is due 75, and none is no chance."""
    g = Gate.fit(history(), refs=REFS, drift_block=None)
    d = batch(n=400, seed=301)
    v = g.check(d[d.region != "N"].reset_index(drop=True), DAY, REFS)
    assert v.block and any(b.rule.startswith("region=N keeps at least") for b in said_by(v, "presence", "clear"))


def test_a_rules_file_of_0_7_0_keeps_its_verdicts_on_a_small_batch():
    """It holds no usual shares, so no batch is too small for it: what 0.7.0 blocked, it blocks."""
    g = Gate.load(COMPAT / "rules-0.7.0-presence.json")
    st = g.added["presence"]
    assert "usual" not in st
    c, k, lo = st["watch"][0]
    other = [x[1] for x in st["watch"] if x[0] == c and x[1] != k][0]
    (said,) = [x for x in A.check_presence(dict(st, always=[]), pd.DataFrame({c: [other] * 40}))
               if x[0].startswith("%s=%s " % (c, k))]
    assert said[3] == "clear" and TOO_FEW not in said[0]


# ================================================================ one value in two spellings

def test_a_value_spelled_two_ways_in_a_batch_is_counted_once(gate):
    """One row says "N " where the rest say N. 0.7.0 counted the last spelling it met and took the region for gone."""
    d = batch(seed=77)
    d["region"] = d["region"].astype(object)
    d.loc[d.index[d.region == "N"][0], "region"] = "N "
    v = gate.check(d, DAY, REFS)
    assert not [b for b in said_by(v, "presence") if b.rule.startswith("region=N ")], v.reasons
    assert not v.block, v.reasons


def test_a_value_spelled_two_ways_in_history_is_learned_once():
    hist = history()
    day, d = hist[3]
    d = d.copy()
    d["region"] = d["region"].astype(object)
    d.loc[d.index[d.region == "N"][0], "region"] = "N "
    hist[3] = (day, d)
    floors = {(c, k): lo for c, k, lo in Gate.fit(hist, refs=REFS).added["presence"]["watch"]}
    assert floors[("region", "N")] > 0.15                          # a quarter of the rows, not one row in 2,000
    assert ("region", "N ") not in floors


def test_add_presence_is_still_accepted_and_adds_nothing(gate):
    asked = Gate.fit(history(), refs=REFS, add=["presence"]).to_dict()
    mine = gate.to_dict()
    asked.pop("fitted"), mine.pop("fitted")
    assert asked == mine


def test_skip_presence_gives_the_default_fit_of_0_7_0():
    """The same history as tests/data/compat/make.py gave the released 0.7.0: the same rules, the same checks beside
    them, and the verdicts 0.7.0 gave on every case."""
    m = make()
    was = stored("rules-0.7.0.json")
    g = Gate.fit(m.history(), refs=COMPAT_REFS, skip=["presence"])
    now = g.to_dict()
    assert now["format"] == was["format"] == 5 and sorted(now["added"]) == sorted(was["added"])
    assert "presence" not in now["added"]
    assert [R.describe(r) for r in g.rules] == [R.describe(r) for r in Gate.load(COMPAT / "rules-0.7.0.json").rules]
    cs = compat_cases()
    for name, w in stored("verdicts-0.7.0.json").items():
        same_verdict(ask(g, name, cs), w, name)


def test_the_default_fit_holds_the_floors_0_7_0_learned_with_presence_added():
    """The floors are the ones 0.7.0 learned from the same history with --add presence, and on every stored case the
    verdict is the one 0.7.0 gave with it (no case there has a value absent)."""
    m = make()
    was = stored("rules-0.7.0-presence.json")
    g = Gate.fit(m.history(), refs=COMPAT_REFS)
    now = g.to_dict()
    assert now["format"] == was["format"] == 5 and sorted(now["added"]) == sorted(was["added"])
    mine, theirs = now["added"]["presence"], was["added"]["presence"]
    assert sorted((c, k) for c, k, _ in mine["watch"]) == sorted((c, k) for c, k, _ in theirs["watch"])
    floors = {(c, k): lo for c, k, lo in theirs["watch"]}
    assert all(lo == pytest.approx(floors[(c, k)]) for c, k, lo in mine["watch"])
    assert mine["always"] == [] and len(theirs["always"]) == 49
    assert [R.describe(r) for r in g.rules] == [R.describe(r) for r in Gate.load(COMPAT / "rules-0.7.0.json").rules]
    cs = compat_cases()
    for name, w in stored("verdicts-0.7.0-presence.json").items():
        same_verdict(ask(g, name, cs), w, name)


def test_cli_fit_holds_presence_unless_it_is_skipped(files, tmp_path, capsys):
    assert sorted(Gate.load(files["rules"]).added) == ["completeness_all", "presence", "resend_hash"]
    assert run(files["fit"] + [str(tmp_path / "skipped.json"), "--skip", "presence"]) == 0
    assert "presence" not in Gate.load(tmp_path / "skipped.json").added
    assert run(files["fit"] + [str(tmp_path / "asked.json"), "--add", "presence"]) == 0
    assert stored_at(tmp_path / "asked.json") == stored_at(files["rules"])
    assert run(["check", files["lost"], "-r", files["rules"]] + files["tail"]) == 1
    assert run(["check", files["lost"], "-r", str(tmp_path / "skipped.json")] + files["tail"]) == 0
    capsys.readouterr()


def test_the_help_of_fit_names_presence_as_a_default_and_absent_values_as_experimental(capsys):
    with pytest.raises(SystemExit):
        C.main(["fit", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    skip = text.split("--skip SKIP")[-1].split("--add ADD")[0]      # [-1]: the usage line names the options too
    add = text.split("--add ADD")[-1].split("--numeric")[0]
    assert "presence" in skip and "absent_values" not in skip
    assert "absent_values" in add and "presence" not in add.replace("absent_values", "")


# ================================================================ absent_values: the other line, experimental

def test_absent_values_holds_what_0_7_0_held_under_presence():
    m = make()
    theirs = stored("rules-0.7.0-presence.json")["added"]["presence"]
    g = Gate.fit(m.history(), refs=COMPAT_REFS, add=["absent_values"])
    mine = g.added["absent_values"]
    assert list(mine) == ["always", "absent_hist"]
    assert sorted(map(tuple, mine["always"])) == sorted(map(tuple, theirs["always"]))
    assert mine["absent_hist"] == pytest.approx(theirs["absent_hist"])
    assert g.added["presence"]["always"] == []                     # the value lists are kept apart
    assert g.to_dict()["format"] == 5


def test_absent_values_catches_the_thin_store_that_the_floor_does_not_hold(gate, both):
    lost = without_store(THIN)
    v = gate.check(lost, DAY, REFS)
    assert not v.block and not [b for b in v.breaks if "store=%d" % THIN in b.rule], str(v)
    v = both.check(lost, DAY, REFS)
    (told,) = said_by(v, "absent_values")
    assert v.block and told.level == "clear" and not told.floor, str(v)
    assert told.rule == "%s: 1 of 69 (store=%d)" % (ABSENT, THIN)
    assert told.rate == pytest.approx(1 / 69) and told.tolerance == 0
    (line,) = [x for x in str(v).splitlines() if ABSENT in x]
    assert "% of values" in line and "of rows" not in line         # a share of the values, not of the rows
    report = dict(v.to_dict(), batchgate="0.8.0", checked=None)
    (row,) = [x for x in C.markdown(report).splitlines() if ABSENT in x]
    assert "% of values" in row and row.rstrip(" |").endswith("absent_values")


def test_absent_values_says_nothing_on_clean_batches_of_this_history(both):
    for seed in range(300, 330):
        v = both.check(batch(seed=seed), DAY, REFS)
        assert not v.block and not said_by(v, "absent_values"), str(v)


def test_a_store_the_floor_holds_is_told_once_by_each_check(both):
    v = both.check(without_store(117), DAY, REFS)
    assert v.block and len(said_by(v, "presence", "clear")) == 1 and len(said_by(v, "absent_values", "clear")) == 1
    assert v.reasons == ["2 rule(s) clearly broken"]


def test_absent_values_without_presence():
    g = Gate.fit(history(), refs=REFS, add=["absent_values"], skip=["presence"])
    assert "absent_values" in g.added and "presence" not in g.added
    v = g.check(without_store(117), DAY, REFS)
    assert v.block and [b.source for b in v.breaks if b.level == "clear"] == ["absent_values"]


def test_cli_add_absent_values(files, capsys):
    assert sorted(Gate.load(files["both"]).added) == ["absent_values", "completeness_all", "presence", "resend_hash"]
    assert run(["check", files["thin"], "-r", files["rules"]] + files["tail"]) == 0
    assert run(["check", files["thin"], "-r", files["both"]] + files["tail"]) == 1
    assert ABSENT in capsys.readouterr().out
    assert run(["info", files["both"]]) == 0
    assert "absent_values" in capsys.readouterr().out


# ================================================================ a rules file of 0.7.0 that holds presence

def test_a_rules_file_of_0_7_0_keeps_both_lines_of_its_presence():
    """As the released 0.7.0 answered (asked on 27 Dec 2026): store 100 gone from the good case is a clear break of
    the line that counts absent values, said by presence, and it blocks."""
    g = Gate.load(COMPAT / "rules-0.7.0-presence.json")
    assert len(g.added["presence"]["always"]) == 49 and "absent_values" not in g.added
    good = compat_cases()["good"]
    v = g.check(good[good.store != 100].reset_index(drop=True), COMPAT_DAY, COMPAT_REFS)
    assert v.block and v.reasons == ["1 rule(s) clearly broken"]
    firm = [(b.rule, b.level, b.source, b.floor) for b in v.breaks if b.level != "note"]
    assert firm == [("%s: 1 of 49 (store=100)" % ABSENT, "clear", "presence", False)]
    assert [b.rule for b in v.breaks if b.level == "note"] == ["qty=9 keeps at least 7.33% of rows (today 5.14%)"]


def test_saving_a_rules_file_of_0_7_0_again_changes_nothing_in_its_presence(tmp_path):
    was = stored("rules-0.7.0-presence.json")
    Gate.load(COMPAT / "rules-0.7.0-presence.json").save(tmp_path / "again.json")
    now = json.loads((tmp_path / "again.json").read_text(encoding="utf-8"))
    assert now["added"] == was["added"] and now["format"] == was["format"] and list(now) == list(was)


# ================================================================ letting one value go

def test_drop_value_lets_one_value_go(held):
    path, g = held
    lost = without_store(117)
    before = json.loads(json.dumps(g.added["presence"]))
    assert g.check(lost, DAY, REFS).block
    assert g.drop_value("store", 117) == "store=117"
    now = g.added["presence"]
    assert [w for w in before["watch"] if w[:2] != ["store", "117"]] == now["watch"]          # the others as they were
    assert len(now["watch"]) == len(before["watch"]) - 1
    assert now["always"] == before["always"] and now["absent_hist"] == before["absent_hist"]
    v = g.check(lost, DAY, REFS)
    assert not v.block and not [b for b in v.breaks if "store=117" in b.rule], str(v)
    assert g.check(without_store(118), DAY, REFS).block            # every other store is still held


@pytest.mark.parametrize("value", [117, "117", 117.0, np.int64(117), " 117 "])
def test_drop_value_takes_the_value_in_any_spelling(held, value):
    g = held[1]
    assert g.drop_value("store", value) == "store=117"
    assert not g.check(without_store(117), DAY, REFS).block


def test_drop_value_lets_it_go_from_both_checks(both, tmp_path):
    both.save(tmp_path / "both.json")
    g = Gate.load(tmp_path / "both.json")
    was = json.loads(json.dumps(g.added))
    assert g.drop_value("store", 117) == "store=117"
    assert ["store", "117"] not in g.added["absent_values"]["always"]
    assert len(g.added["absent_values"]["always"]) == len(was["absent_values"]["always"]) - 1
    assert g.added["absent_values"]["absent_hist"] == was["absent_values"]["absent_hist"]
    assert not [w for w in g.added["presence"]["watch"] if w[:2] == ["store", "117"]]
    assert not g.check(without_store(117), DAY, REFS).block
    assert g.drop_value("store", THIN) == "store=%d" % THIN        # held by absent_values alone
    assert len(g.added["presence"]["watch"]) == len(was["presence"]["watch"]) - 1
    assert not g.check(without_store(THIN), DAY, REFS).block
    assert g.check(without_store(118), DAY, REFS).block


def test_drop_value_refuses_what_is_not_held(held, plain):
    g = held[1]
    before = json.dumps(g.to_dict(), sort_keys=True)
    for column, value in (("store", 999), ("store", THIN), ("no_such_column", 1), ("net", 1.0)):
        with pytest.raises(ValueError):
            g.drop_value(column, value)
    assert json.dumps(g.to_dict(), sort_keys=True) == before
    g.drop_value("store", 117)
    with pytest.raises(ValueError):
        g.drop_value("store", 117)                                  # it is gone already
    with pytest.raises(ValueError) as e:
        plain.drop_value("store", 117)
    assert "presence" in str(e.value)


def test_a_file_saved_after_drop_value_is_the_same_kind_of_file(held, tmp_path):
    """Nothing in the file's form changes, so 0.7.0 reads it as it reads any file with presence."""
    path, g = held
    was = json.loads(path.read_text(encoding="utf-8"))
    g.drop_value("store", 117)
    g.save(tmp_path / "again.json")
    now = json.loads((tmp_path / "again.json").read_text(encoding="utf-8"))
    assert now["format"] == was["format"] == 5 and list(now) == list(was)
    assert list(now["added"]) == list(was["added"]) and list(now["added"]["presence"]) == list(was["added"]["presence"])
    assert ["store", "117"] not in [x[:2] for part in ("watch", "usual") for x in now["added"]["presence"][part]]
    assert len(now["added"]["presence"]["usual"]) == len(now["added"]["presence"]["watch"]) == 67
    for key in now:
        if key != "added":
            assert now[key] == was[key], key
    for name in now["added"]:
        if name != "presence":
            assert now["added"][name] == was["added"][name], name
    assert not Gate.load(tmp_path / "again.json").check(without_store(117), DAY, REFS).block


def test_drop_value_works_on_a_rules_file_of_0_7_0():
    """Its presence holds both lists: the value goes from both, and what the file says of other things stays."""
    g = Gate.load(COMPAT / "rules-0.7.0-presence.json")
    cs = compat_cases()
    v = ask(g, "thin_channel", cs)
    assert v.block and [b for b in said_by(v, "presence", "clear") if "channel=phone" in b.rule]
    assert g.drop_value("channel", "phone") == "channel=phone"
    p = g.added["presence"]
    assert ["channel", "phone"] not in p["always"] and len(p["always"]) == 48
    assert not [w for w in p["watch"] if w[:2] == ["channel", "phone"]]
    assert not ask(g, "thin_channel", cs).block
    same_verdict(ask(g, "tax_dropped", cs), stored("verdicts-0.7.0-presence.json")["tax_dropped"], "tax_dropped")
    assert g.drop_value("store", 100) == "store=100"               # held by the list of the other line only
    good = cs["good"]
    assert not g.check(good[good.store != 100].reset_index(drop=True), COMPAT_DAY, COMPAT_REFS).block


def test_cli_drop_value(files, tmp_path, capsys):
    rules = tmp_path / "rules.json"
    rules.write_bytes(Path(files["rules"]).read_bytes())
    check = ["check", files["lost"], "-r", str(rules)] + files["tail"]
    assert run(check) == 1
    capsys.readouterr()
    assert run(["drop", str(rules), "--value", "store=117"]) == 0
    said = capsys.readouterr()
    assert "dropped" in said.out and "store=117" in said.out and said.err == ""
    assert run(check) == 0
    assert run(["drop", str(rules), "1", "--value", "store=118", "--value", "region=N"]) == 0      # both kinds at once
    out = capsys.readouterr().out
    assert out.count("dropped") == 3 and "store=118" in out and "region=N" in out
    g = Gate.load(rules)
    assert len(g.rules) == len(Gate.load(files["rules"]).rules) - 1
    held = [w[:2] for w in g.added["presence"]["watch"]]
    assert ["store", "118"] not in held and ["region", "N"] not in held and ["store", "119"] in held


def test_cli_drop_by_number_alone_is_as_it_was(files, tmp_path, capsys):
    rules = tmp_path / "rules.json"
    rules.write_bytes(Path(files["rules"]).read_bytes())
    was = Gate.load(rules)
    assert run(["drop", str(rules), "2", "1"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 and all(x.startswith("dropped: ") for x in out)
    now = Gate.load(rules)
    assert [R.describe(r) for r in now.rules] == [R.describe(r) for r in was.rules[2:]]
    assert now.added["presence"] == was.added["presence"]


@pytest.mark.parametrize("args", [["--value", "store=999"], ["--value", "store"], ["--value", "nothing=1"], [],
                                  ["1", "--value", "store=999"], ["999", "--value", "store=117"],
                                  ["--value", "store=117", "--value", "store=117"]])
def test_cli_drop_refuses_and_leaves_the_file_as_it_was(files, tmp_path, capsys, args):
    rules = tmp_path / "rules.json"
    rules.write_bytes(Path(files["rules"]).read_bytes())
    assert run(["drop", str(rules)] + args) == 2
    said = capsys.readouterr()
    assert said.err.strip() and "dropped" not in said.out
    assert rules.read_bytes() == Path(files["rules"]).read_bytes()


def test_cli_drop_value_on_a_file_without_presence(files, tmp_path, capsys):
    rules = tmp_path / "skipped.json"
    assert run(files["fit"] + [str(rules), "--skip", "presence"]) == 0
    capsys.readouterr()
    assert run(["drop", str(rules), "--value", "store=117"]) == 2
    assert "presence" in capsys.readouterr().err


# ================================================================ show says what is held

def listed(out):
    """What `show --values` listed: {check: {column: [values]}}. A check begins a line with its name and a colon; the
    lines under it are `  column: a, b, c`."""
    found, check = {}, None
    for line in out.splitlines():
        m = re.fullmatch(r"(presence|absent_values): .*", line)
        if m:
            check = m.group(1)
            found[check] = {}
            continue
        m = re.fullmatch(r"  (\w+): (.+)", line)
        if m and check:
            found[check][m.group(1)] = m.group(2).split(", ")
        elif not line.startswith(" "):
            check = None
    return found


def pairs(columns):
    return sorted((c, k) for c, ks in columns.items() for k in ks)


def test_show_says_how_many_values_presence_holds(files, capsys):
    g = Gate.load(files["rules"])
    assert run(["show", files["rules"]]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:len(g.rules)] == g.describe()                      # the rules first, numbered as before
    (line,) = [x for x in out[len(g.rules):] if x.startswith("presence:")]
    assert "68 values" in line and "--values" in line
    assert not [x for x in out if x.startswith("absent_values:")]
    assert listed("\n".join(out)) == {"presence": {}}              # the values themselves only when asked for


def test_show_values_lists_what_presence_holds(files, capsys):
    p = Gate.load(files["rules"]).added["presence"]
    assert run(["show", files["rules"], "--values"]) == 0
    out = capsys.readouterr().out
    found = listed(out)
    assert list(found) == ["presence"]
    assert pairs(found["presence"]) == sorted((c, k) for c, k, _ in p["watch"])
    assert found["presence"]["region"] == ["E", "N", "S", "W"]     # the values of a column in order
    assert found["presence"]["store"][:3] == ["100", "101", "102"] and str(THIN) not in found["presence"]["store"]
    assert "--value" in out.replace("--values", "")                # and how to let one go


def test_show_names_absent_values_when_the_file_holds_it(files, capsys):
    a = Gate.load(files["both"]).added["absent_values"]
    assert run(["show", files["both"]]) == 0
    out = capsys.readouterr().out.splitlines()
    (line,) = [x for x in out if x.startswith("absent_values:")]
    assert "69 values" in line
    assert run(["show", files["both"], "--values"]) == 0
    found = listed(capsys.readouterr().out)
    assert list(found) == ["presence", "absent_values"]
    assert pairs(found["absent_values"]) == sorted(map(tuple, a["always"]))
    assert str(THIN) in found["absent_values"]["store"] and str(THIN) not in found["presence"]["store"]


def test_show_values_of_a_rules_file_of_0_7_0_lists_both_lists_of_its_presence(capsys):
    p = stored("rules-0.7.0-presence.json")["added"]["presence"]
    assert run(["show", str(COMPAT / "rules-0.7.0-presence.json"), "--values"]) == 0
    found = listed(capsys.readouterr().out)
    assert pairs(found["presence"]) == sorted((c, k) for c, k, _ in p["watch"])
    assert pairs(found["absent_values"]) == sorted(map(tuple, p["always"]))


def test_show_on_a_file_without_presence(files, tmp_path, capsys):
    rules = tmp_path / "skipped.json"
    assert run(files["fit"] + [str(rules), "--skip", "presence"]) == 0
    capsys.readouterr()
    assert run(["show", str(rules)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == Gate.load(rules).describe()         # as every version showed it
    assert run(["show", str(rules), "--values"]) == 0
    assert "presence" in capsys.readouterr().out
    assert run(["show", str(COMPAT / "rules-0.3.1.json"), "--values"]) == 0
    capsys.readouterr()
