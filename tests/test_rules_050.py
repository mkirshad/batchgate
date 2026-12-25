"""0.5.0, two experimental kinds of rule, off unless asked for with add=:

  product        amount = qty x price, also with a fixed number in it (liters = 0.001 x qty x ml)
  non_negative   price never negative; inside one group (amount never negative when kind=sale) it is a note only

Returns are part of the test data on purpose: a return has a negative quantity and a negative amount, and a
settlement line has no quantity at all. Neither may break a product rule or raise a false alarm."""
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import batchgate
from batchgate import Gate
from batchgate import rules as R
from batchgate.cli import main

ROOT = Path(__file__).resolve().parents[1]
DAY = "2024-02-10"
BOTH = ["product", "non_negative"]
EVERY_OTHER = list(R.KINDS) + ["resend_hash", "completeness_all"]


def sales(day=DAY, n=1500, seed=0, returns=0.08, fees=0.0, adjust=0.0):
    """Invoice lines. A return has a negative whole-number quantity. A fee line (a settlement) has no quantity and
    no price, only an amount. An adjustment has a quantity and a price and an amount typed by hand.
    Shop A takes no returns."""
    rng = np.random.default_rng(seed)
    shop = rng.choice(["A", "B", "C"], n)
    kind = np.where((rng.random(n) < returns * 1.5) & (shop != "A"), "return", "sale").astype(object)
    qty = rng.integers(1, 21, n)
    qty = np.where(kind == "return", -qty, qty)
    price = rng.gamma(2.0, 15.0, n).round(2) + 0.5
    ml = rng.choice([375.0, 750.0, 1000.0, 1750.0], n, p=[0.2, 0.45, 0.2, 0.15])
    df = pd.DataFrame({
        "sold_at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
        "line_id": np.arange(n) + seed * 100000, "shop": shop, "kind": kind,
        "qty": qty, "price": price, "amount": (qty * price).round(2),
        "ml": ml, "liters": (qty * ml / 1000.0).round(3),
        "gross": (1.17 * qty * price).round(2),
        "weight": rng.gamma(3.0, 2.0, n).round(3)})
    if adjust:
        m = rng.random(n) < adjust
        df.loc[m, "kind"] = "adjust"
        df.loc[m, "qty"] = np.abs(df.loc[m, "qty"])
        df.loc[m, "liters"] = (df.loc[m, "qty"] * df.loc[m, "ml"] / 1000.0).round(3)
        df.loc[m, "amount"] = rng.gamma(2.0, 30.0, int(m.sum())).round(2)
        df.loc[m, "gross"] = (df.loc[m, "amount"] * 1.17).round(2)
    if fees:
        m = rng.random(n) < fees
        df.loc[m, "kind"] = "fee"
        df["qty"] = df["qty"].astype(float)
        df.loc[m, ["qty", "price", "ml", "liters"]] = np.nan
        df.loc[m, "amount"] = -rng.choice([1.5, 2.5, 4.0], int(m.sum()))
        df.loc[m, "gross"] = df.loc[m, "amount"]
    return df


def hist(days=30, **kw):
    return [(d, sales(d, seed=i, **kw)) for i, d in enumerate(pd.date_range("2024-01-01", periods=days))]


def texts(gate, kind=None):
    return [R.describe(r) for r in gate.rules if kind is None or r["type"] == kind]


def named(v, level=None):
    return [b.rule for b in v.breaks if level is None or b.level == level]


def run(args):
    try:
        return main(args)
    except SystemExit as e:
        return e.code


@pytest.fixture(scope="module")
def plain():
    return Gate.fit(hist())


@pytest.fixture(scope="module")
def both():
    return Gate.fit(hist(), add=BOTH)


@pytest.fixture(scope="module")
def only_product():
    return Gate.fit(hist(), add=["product"], drift_block=None)


@pytest.fixture(scope="module")
def only_sign():
    return Gate.fit(hist(), add=["non_negative"], drift_block=None)


# ---------------------------------------------------------------- switching them on

def test_both_kinds_are_off_unless_asked_for(plain):
    assert R.EXPERIMENTAL[:2] == ("product", "non_negative")            # 0.6.0 adds a third after them
    assert not set(R.EXPERIMENTAL) & set(R.KINDS)
    assert not [r for r in plain.rules if r["type"] in R.EXPERIMENTAL]
    assert plain.to_dict()["format"] == 5                       # since 0.6.0 every newly fitted file is format 5


def test_add_switches_on_one_or_both(plain, both, only_product, only_sign):
    assert {r["type"] for r in only_product.rules} & set(R.EXPERIMENTAL) == {"product"}
    assert {r["type"] for r in only_sign.rules} & set(R.EXPERIMENTAL) == {"non_negative"}
    assert {r["type"] for r in both.rules} & set(R.EXPERIMENTAL) == {"product", "non_negative"}
    # the rules 0.4.0 learns stay first and in their order, so their numbers in `show` and `drop` do not move
    assert texts(both)[:len(plain.rules)] == texts(plain)
    assert all(r["type"] in R.EXPERIMENTAL for r in both.rules[len(plain.rules):])


def test_an_unknown_name_is_refused_and_the_message_lists_the_new_ones():
    with pytest.raises(ValueError) as e:
        Gate.fit(hist(10), add=["products"])
    assert "product" in str(e.value) and "non_negative" in str(e.value) and "presence" in str(e.value)


def test_clean_batches_pass_with_both_on(both):
    for i in range(20):
        v = both.check(sales(seed=200 + i), DAY)
        assert not v.block, str(v)
        assert not [t for t in named(v) if " x " in t or "never negative" in t], str(v)


# ---------------------------------------------------------------- product

def test_learns_amount_is_qty_times_price_with_returns_in_history(only_product):
    """qty is a whole-number column and a tenth of the lines are returns with a negative quantity."""
    assert pd.api.types.is_integer_dtype(hist(1)[0][1]["qty"])
    assert "amount = qty x price" in texts(only_product, "product")
    r = next(r for r in only_product.rules if R.describe(r) == "amount = qty x price")
    assert r["a"] == "amount" and r["parts"] == ["qty", "price"] and r["k"] == 1 and not r["when"]
    assert r["hist_max"] == 0.0


def test_learns_a_product_with_a_fixed_number_in_it(only_product):
    """liters = 0.001 x qty x ml: one factor has four values only. gross = 1.17 x qty x price is rounded to a cent."""
    got = texts(only_product, "product")
    assert "liters = 0.001 x qty x ml" in got, got
    assert "gross = 1.17 x qty x price" in got, got
    assert sorted(got) == ["amount = qty x price", "gross = 1.17 x qty x price", "liters = 0.001 x qty x ml"], got


def test_a_quantity_changed_and_the_amount_left_is_blocked(only_product, plain):
    bad = sales(seed=301)
    hit = np.random.default_rng(1).random(len(bad)) < 0.10
    bad["qty"] = bad["qty"].where(~hit, bad["qty"] + 3)
    v = only_product.check(bad, DAY)
    assert v.block and "amount = qty x price" in named(v, "clear"), str(v)
    b = next(b for b in v.breaks if b.rule == "amount = qty x price")
    assert 0.08 < b.rate < 0.12 and b.tolerance == 0.0 and b.source == "rule"
    assert not [t for t in named(plain.check(bad, DAY)) if " x " in t]             # 0.4.0 has no rule to name here


def test_a_price_in_another_unit_is_blocked(only_product):
    bad = sales(seed=302)
    bad["price"] = bad["price"] * 100                                  # cents where the amount is in whole units
    v = only_product.check(bad, DAY)
    assert v.block and {"amount = qty x price", "gross = 1.17 x qty x price"} <= set(named(v, "clear")), str(v)


def test_a_day_of_many_returns_breaks_no_product_rule(only_product):
    busy = sales(seed=303, returns=0.45)
    assert (busy["amount"] < 0).mean() > 0.25
    v = only_product.check(busy, DAY)
    assert not [t for t in named(v) if " x " in t], str(v)


def test_lines_with_no_quantity_are_left_out_of_a_product():
    """Settlement lines: no quantity, no price, a negative amount. They neither stop the rule from being learned nor
    break it, however many there are on one day."""
    g = Gate.fit(hist(fees=0.05), add=["product"], drift_block=None)
    assert "amount = qty x price" in texts(g, "product")
    v = g.check(sales(seed=304, fees=0.40), DAY)
    assert not [t for t in named(v) if " x " in t], str(v)
    bad = sales(seed=305, fees=0.05)
    bad.loc[bad.index[:200], "amount"] += 7.0
    assert "amount = qty x price" in named(g.check(bad, DAY), "clear")


def test_a_product_that_holds_in_some_groups_is_learned_for_those_groups():
    """A tenth of the lines are adjustments with an amount typed by hand: the product holds for sales and returns."""
    g = Gate.fit(hist(adjust=0.10), add=["product"], drift_block=None)
    got = texts(g, "product")
    assert "amount = qty x price when kind=sale" in got and "amount = qty x price when kind=return" in got, got
    assert "amount = qty x price" not in got and not [t for t in got if "kind=adjust" in t], got
    r = next(r for r in g.rules if R.describe(r) == "amount = qty x price when kind=sale")
    assert r["when"] == {"kind": "sale"}
    assert not [t for t in named(g.check(sales(seed=306, adjust=0.30), DAY)) if " x " in t]
    bad = sales(seed=307, adjust=0.10)
    sale = bad.index[bad["kind"] == "sale"][:150]
    bad.loc[sale, "amount"] = bad.loc[sale, "amount"] + 1.0
    v = g.check(bad, DAY)
    assert v.block and "amount = qty x price when kind=sale" in named(v, "clear"), str(v)


def test_fee_columns_that_hardly_change_give_no_product_rule():
    """Three fee columns that hold one value on 97% of lines: surcharge = 5 x base x rate is true of every line and
    says nothing."""
    def fees(day, seed):
        rng = np.random.default_rng(seed)
        n = 1500
        base = np.where(rng.random(n) < 0.97, 0.5, 0.0)
        rate = np.where(rng.random(n) < 0.97, 1.0, 0.3)
        return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                             "base": base, "rate": rate, "surcharge": (5 * base * rate).round(2),
                             "fare": rng.gamma(2.0, 9.0, n).round(2)})
    g = Gate.fit([(d, fees(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))], add=["product"])
    assert texts(g, "product") == []


def test_a_factor_that_is_one_value_on_nearly_every_line_gives_no_product_rule():
    """gross is always 1.17 x amount. A discount column is 1.0 on all but 21 of 1,500 lines, so
    gross = 1.17 x amount x discount "holds" on 98.6% of every past batch though gross does not depend on the
    discount at all, and it would break on the first day with more discounts. A factor whose most frequent value
    covers more than 97% of its lines takes part in no product."""
    def with_discount(day, seed, lines=21):
        df = sales(day, seed=seed)
        df["discount"] = 1.0
        df.loc[np.random.default_rng(seed + 700).choice(len(df), lines, replace=False), "discount"] = 0.5
        return df
    h = [(d, with_discount(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    g = Gate.fit(h, add=["product"], drift_block=None)
    got = texts(g, "product")
    assert not [t for t in got if "discount" in t], got
    assert "amount = qty x price" in got and "gross = 1.17 x qty x price" in got, got
    v = g.check(with_discount(DAY, 380, lines=300), DAY)                 # a day of many discounts
    assert not [t for t in named(v) if " x " in t], str(v)


def test_a_column_of_very_small_values_gets_no_product_rule():
    """The tolerance is one cent. For a column whose values are all under a cent, any product "holds", and the rule
    would say nothing. So a target must spread by at least 1 (its 90th percentile less its 10th) over the rows the
    rule is learned from: the whole sample, or the group for a group rule."""
    def tiny(day, seed):
        df = sales(day, seed=seed, adjust=0.20)
        rng = np.random.default_rng(seed + 900)
        df["fraction"] = rng.uniform(0, 0.008, len(df)).round(4)
        # small for sales only: the whole column spreads, the group kind=sale does not
        df["part"] = np.where(df["kind"] == "sale", rng.uniform(0, 0.008, len(df)).round(4),
                              rng.gamma(2.0, 40.0, len(df)).round(2))
        return df
    h = [(d, tiny(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    assert pd.concat([df["part"] for _, df in h]).quantile(0.9) > 5
    g = Gate.fit(h, add=["product"])
    got = [R.describe(r) for r in g.rules if r["type"] == "product" and r["a"] in ("fraction", "part")]
    assert got == [], got
    assert "liters = 0.001 x qty x ml" in texts(g, "product")


def test_a_factor_that_hardly_moves_gives_no_product_rule():
    """A county number runs from 19001 to 19060: as a factor it is as good as a fixed number, and
    gal = k x county x lit would only be gal = 0.264 x lit in disguise. A factor's 99th percentile must be at least
    5% above its 1st (in size). The true product, gal = 0.000264172 x q x ml, is learned."""
    def liquor(day, seed):
        rng = np.random.default_rng(seed)
        n = 1500
        q = rng.integers(1, 5, n)
        ml = rng.choice([375.0, 750.0, 1000.0, 1750.0], n)
        lit = (q * ml / 1000.0).round(3)
        return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                             "county": 19001 + rng.integers(0, 60, n), "q": q, "ml": ml, "lit": lit,
                             "gal": (lit * 0.264172).round(2)})
    h = [(d, liquor(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    g = Gate.fit(h, add=["product"], skip=["resend_hash"])         # few different rows here: that check would warn
    prods = [r for r in g.rules if r["type"] == "product"]
    assert not [R.describe(r) for r in prods if "county" in r["parts"]], texts(g, "product")
    gal = [r for r in prods if r["a"] == "gal" and r["parts"] == ["q", "ml"]]
    # the fixed number is found closely: the middle ratio alone gives 0.000264762 here, since q x ml takes few values
    assert len(gal) == 1 and abs(gal[0]["k"] - 0.000264172) < 5e-8 and not gal[0]["when"], texts(g, "product")
    assert "lit = 0.001 x q x ml" in texts(g, "product")


def test_a_missing_factor_column_blocks(only_product):
    v = only_product.check(sales(seed=308).drop(columns=["price"]), DAY)
    assert v.block and "amount = qty x price (column missing)" in named(v, "clear"), str(v)


# ---------------------------------------------------------------- never negative, a whole column

def test_learns_never_negative_for_amount_columns_without_negatives(only_sign):
    got = texts(only_sign, "non_negative")
    for want in ("price never negative", "weight never negative"):
        assert want in got, got
    assert "amount never negative" not in got and "gross never negative" not in got     # a tenth are returns
    whole = [r for r in only_sign.rules if r["type"] == "non_negative" and not r["when"]]
    assert all(only_sign.kinds[r["a"]] == "numeric" for r in whole)      # amounts only: no code, key or id column
    assert all(r["hist_max"] == 0.0 for r in whole)


def test_a_flipped_sign_is_blocked(only_sign):
    bad = sales(seed=310)
    hit = np.random.default_rng(2).random(len(bad)) < 0.10
    bad["weight"] = bad["weight"].where(~hit, -bad["weight"])
    v = only_sign.check(bad, DAY)
    assert v.block and "weight never negative" in named(v, "clear"), str(v)
    assert 0.08 < next(b.rate for b in v.breaks if b.rule == "weight never negative") < 0.12


def test_empty_values_are_not_negative(only_sign):
    df = sales(seed=311)
    df["weight"] = np.nan
    assert "weight never negative" not in named(only_sign.check(df, DAY))


def test_zero_is_not_negative():
    """A deposit is 0.00 on a third of the lines."""
    def with_deposit(day, seed):
        df = sales(day, seed=seed)
        df["deposit"] = np.random.default_rng(seed + 800).choice([0.0, 0.25, 2.5, 7.75], len(df), p=[0.34, 0.22, 0.22, 0.22])
        return df
    g = Gate.fit([(d, with_deposit(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))],
                 add=["non_negative"], drift_block=None)
    r = next(r for r in g.rules if R.describe(r) == "deposit never negative")
    assert r["hist_max"] == 0.0
    v = g.check(with_deposit(DAY, 390), DAY)
    assert "deposit never negative" not in named(v) and not v.block, str(v)


def test_a_column_with_a_few_returns_keeps_its_share_of_them():
    """Under 2% of lines negative on every past day: the rule is kept with that share as its tolerance, so the usual
    returns pass and a flipped sign does not."""
    h = hist(returns=0.008)
    assert 0 < max((df["amount"] < 0).mean() for _, df in h) < 0.02
    g = Gate.fit(h, add=["non_negative"], drift_block=None)
    r = next(r for r in g.rules if R.describe(r) == "amount never negative")
    assert 0 < r["hist_max"] < 0.02
    for i in range(10):
        assert "amount never negative" not in named(g.check(sales(seed=320 + i, returns=0.008), DAY))
    bad = sales(seed=330, returns=0.008)
    bad.loc[bad.index[:150], "amount"] = -bad.loc[bad.index[:150], "amount"].abs()
    v = g.check(bad, DAY)
    assert v.block and "amount never negative" in named(v, "clear"), str(v)


# ---------------------------------------------------------------- never negative inside one group: a note

def test_learns_never_negative_for_the_group_without_returns(only_sign):
    """amount has returns, so there is no rule for the whole column. Sales never have a negative amount. Shop A never
    has one either, but only one group column is used for a column: the one whose groups cover the most lines."""
    got = texts(only_sign, "non_negative")
    assert "amount never negative when kind=sale" in got and "gross never negative when kind=sale" in got, got
    assert not [t for t in got if "shop=" in t], got
    assert not [t for t in got if t.startswith(("price", "weight")) and " when " in t], got     # no negatives at all
    r = next(r for r in only_sign.rules if R.describe(r) == "amount never negative when kind=sale")
    assert r["when"] == {"kind": "sale"} and r["hist_max"] == 0.0


def test_a_break_inside_a_group_is_a_note_and_never_blocks(only_sign):
    for share in (0.05, 1.0):
        bad = sales(seed=340)
        sale = bad.index[bad["kind"] == "sale"]
        hit = sale[:int(len(sale) * share)]
        bad.loc[hit, "amount"] = -bad.loc[hit, "amount"]
        v = only_sign.check(bad, DAY)
        b = next(b for b in v.breaks if b.rule == "amount never negative when kind=sale")
        assert b.level == "note" and b.source == "rule" and abs(b.rate - share) < 0.01, str(v)
        assert not v.block and v.reasons == [], str(v)
        assert re.search(r"^  note +amount never negative when kind=sale  \(", str(v), re.M), str(v)
        d = json.loads(json.dumps(v.to_dict()))
        assert d["verdict"] == "pass" and {"note"} == {x["level"] for x in d["breaks"]}


def test_a_group_rule_also_stands_beside_a_rule_for_the_whole_column():
    g = Gate.fit(hist(returns=0.008), add=["non_negative"])
    got = texts(g, "non_negative")
    assert "amount never negative" in got and "amount never negative when kind=sale" in got, got


def test_a_group_needs_thirty_lines_in_every_past_batch_and_no_negative_in_any():
    def with_vip(day, seed, slip=False):
        df = sales(day, seed=seed)
        vip = df.index[df["kind"] == "sale"][:12]                  # 12 lines a day: too few to say "never"
        df.loc[vip, "kind"] = "vip"
        if slip:
            df.loc[df.index[df["kind"] == "sale"][0], ["qty", "amount", "gross"]] *= -1      # one negative sale, once
        return df
    days = pd.date_range("2024-01-01", periods=30)
    g = Gate.fit([(d, with_vip(d, i)) for i, d in enumerate(days)], add=["non_negative"])
    got = texts(g, "non_negative")
    assert "amount never negative when kind=sale" in got and not [t for t in got if "kind=vip" in t], got
    g = Gate.fit([(d, with_vip(d, i, slip=(i == 17))) for i, d in enumerate(days)], add=["non_negative"])
    assert "amount never negative when kind=sale" not in texts(g, "non_negative")


def test_a_note_rule_stays_a_note_when_its_column_is_missing():
    g = Gate.fit(hist(), add=["non_negative"], skip=EVERY_OTHER, drift_block=None)
    assert {r["type"] for r in g.rules} == {"non_negative"}
    v = g.check(sales(seed=350).drop(columns=["kind"]), DAY)
    assert not v.block, str(v)
    missing = [b for b in v.breaks if "(column missing)" in b.rule]
    assert missing and all(b.level == "note" for b in missing), str(v)
    v = g.check(sales(seed=351).drop(columns=["weight"]), DAY)             # a rule for a whole column still blocks
    assert v.block and "weight never negative (column missing)" in named(v, "clear"), str(v)


# ---------------------------------------------------------------- the rules file

def test_save_and_load_keep_the_new_rules(both, tmp_path):
    both.save(tmp_path / "r.json")
    d = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert d["format"] == 5                    # 4 until 0.6.0; older versions refuse it: "written by a newer batchgate"
    liters = next(r for r in d["rules"] if r["type"] == "product" and r["a"] == "liters")
    assert liters["k"] == 0.001 and liters["parts"] == ["qty", "ml"]
    again = Gate.load(tmp_path / "r.json")
    assert texts(again) == texts(both)
    bad = sales(seed=360)
    bad.loc[bad.index[:200], "amount"] += 5.0
    assert str(again.check(bad, DAY)) == str(both.check(bad, DAY)) and again.check(bad, DAY).block


def test_a_file_from_a_later_format_is_still_refused(both, tmp_path):
    d = both.to_dict()
    d["format"] = 6
    (tmp_path / "later.json").write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ValueError, match="newer batchgate"):
        Gate.load(tmp_path / "later.json")


def test_a_rule_can_be_dropped_by_its_number(tmp_path):
    g = Gate.fit(hist(), add=BOTH)
    n = texts(g).index("amount = qty x price") + 1
    assert g.drop(n) == ["amount = qty x price"] and "amount = qty x price" not in texts(g)


# ---------------------------------------------------------------- the command line

def test_cli_fit_show_check_and_info(tmp_path, capsys):
    pd.concat([df for _, df in hist()], ignore_index=True).to_csv(tmp_path / "history.csv", index=False)
    good, bad = sales(seed=370), sales(seed=371)
    bad.loc[bad.index[:200], "amount"] += 5.0
    good.to_csv(tmp_path / "good.csv", index=False)
    bad.to_csv(tmp_path / "bad.csv", index=False)
    rules = str(tmp_path / "rules.json")
    assert run(["fit", str(tmp_path / "history.csv"), "--split-by", "sold_at", "-o", rules,
                "--add", "product,non_negative"]) == 0
    capsys.readouterr()
    assert run(["show", rules]) == 0
    out = capsys.readouterr().out
    for want in ("amount = qty x price", "liters = 0.001 x qty x ml", "price never negative",
                 "amount never negative when kind=sale"):
        assert want in out, out
    assert run(["check", str(tmp_path / "good.csv"), "-r", rules, "--day", DAY]) == 0
    capsys.readouterr()
    assert run(["check", str(tmp_path / "bad.csv"), "-r", rules, "--day", DAY]) == 1
    assert "amount = qty x price" in capsys.readouterr().out
    assert run(["info", rules]) == 0
    out = capsys.readouterr().out
    assert "format 5" in out and "product 3" in out and re.search(r"non_negative \d", out), out
    assert "amount" not in out and "qty" not in out                          # counts only, as before


def test_cli_refuses_an_unknown_name_and_help_lists_the_new_ones(tmp_path, capsys):
    pd.concat([df for _, df in hist(10)], ignore_index=True).to_csv(tmp_path / "h.csv", index=False)
    assert run(["fit", str(tmp_path / "h.csv"), "--split-by", "sold_at", "-o", str(tmp_path / "r.json"),
                "--add", "products"]) == 2
    assert "product" in capsys.readouterr().err
    assert run(["fit", "--help"]) == 0
    out = capsys.readouterr().out
    assert "product" in out and "non_negative" in out


# ---------------------------------------------------------------- the version and the words

def test_version_and_words_of_0_5_0():
    assert tuple(int(x) for x in batchgate.__version__.split(".")[:2]) >= (0, 5)
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## 0.5.0" in log and log.index("## 0.5.0") < log.index("## 0.4.0")
    entry = log.split("## 0.5.0", 1)[1].split("\n## ", 1)[0]
    assert "product" in entry and "non_negative" in entry and "experimental" in entry.lower()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for want in ("`product`", "`non_negative`", "--add product,non_negative", "amount = qty x price",
                 "never negative"):
        assert want in readme, want
    table = [ln for ln in readme.splitlines() if ln.startswith("| `product`") or ln.startswith("| `non_negative`")]
    assert len(table) == 2 and all("experimental" in ln for ln in table), table
    assert not re.search(r"\b(first|novel|new method)\b", entry, re.I)


# ---------------------------------------------------------------- found in the review of the code

def test_a_factor_that_is_one_value_inside_a_group_gives_no_rule_for_that_group():
    """gross is always 1.17 x amount. A discount is 1.0 on every sale and 0.5 to 0.9 on returns. Over all lines the
    discount moves, but inside kind=sale it is one value, so gross = 1.17 x amount x discount when kind=sale would be
    gross = 1.17 x amount in disguise, and would break on the first day sales get a discount."""
    def lines(day, seed, discounted_sales=0.0):
        df = sales(day, seed=seed, returns=0.10)
        rng = np.random.default_rng(seed + 600)
        df["discount"] = np.where(df["kind"] == "return", rng.choice([0.5, 0.8, 0.9], len(df)), 1.0)
        df.loc[(df["kind"] == "sale") & (rng.random(len(df)) < discounted_sales), "discount"] = 0.9
        return df
    h = [(d, lines(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))]
    g = Gate.fit(h, add=["product"], drift_block=None)
    got = texts(g, "product")
    assert not [t for t in got if "discount" in t], got
    assert "amount = qty x price" in got and "gross = 1.17 x qty x price" in got, got
    v = g.check(lines(DAY, 400, discounted_sales=0.10), DAY)
    assert not [t for t in named(v) if " x " in t], str(v)


def test_a_fixed_number_with_more_than_six_digits_is_kept_whole():
    """kg = 0.45359237 x qty x unit_lb. Cut to six digits (0.453592) it is off by a cent once a line passes 13,000 kg.
    The number keeps the digits the lines can tell, so a day of larger weights breaks nothing."""
    def freight(day, seed, big=1.0):
        rng = np.random.default_rng(seed)
        n = 1500
        qty = rng.integers(1, 200, n)
        lb = (rng.gamma(2.0, 60.0, n) * big).round(2)
        return pd.DataFrame({"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s"),
                             "ref": np.arange(n) + seed * 100000, "qty": qty, "unit_lb": lb,
                             "kg": (0.45359237 * qty * lb).round(2), "cost": rng.gamma(2.0, 3.0, n).round(2)})
    g = Gate.fit([(d, freight(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))],
                 add=["product"], drift_block=None)
    assert texts(g, "product") == ["kg = 0.45359237 x qty x unit_lb"]
    r = next(r for r in g.rules if r["type"] == "product")
    assert r["k"] == 0.45359237 and r["hist_max"] == 0.0
    v = g.check(freight(DAY, 410, big=4.0), DAY)
    assert not [t for t in named(v) if " x " in t], str(v)
    bad = freight(DAY, 411)
    bad["kg"] = (bad["kg"] * 2.20462262).round(2)                       # sent in pounds
    assert "kg = 0.45359237 x qty x unit_lb" in named(g.check(bad, DAY), "clear")


def test_infinite_values_stop_nothing_and_the_new_rules_warn_of_nothing():
    """A few infinite values in every past batch: the product is still learned, and learning and checking the two
    new kinds raise no numpy warning. (The other kinds are left out here: the sum search of 0.4.0 does warn.)"""
    import warnings

    def with_inf(day, seed):
        df = sales(day, seed=seed, returns=0.0)
        df["qty"] = df["qty"].astype(float)
        df.loc[df.index[:3], "price"] = np.inf
        df.loc[df.index[3:6], "amount"] = np.inf
        df.loc[df.index[6:9], "qty"] = 0.0
        df.loc[df.index[6:9], "price"] = np.inf
        return df
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        g = Gate.fit([(d, with_inf(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=30))],
                     add=BOTH, skip=EVERY_OTHER, kinds={"qty": "numeric"}, drift_block=None)
        v = g.check(with_inf(DAY, 420), DAY)
    ours = [w for w in seen if w.filename.replace("\\", "/").endswith("batchgate/rules.py")]
    assert not ours, [str(w.message) for w in ours]
    assert "amount = qty x price" in texts(g, "product") and "qty never negative" in texts(g, "non_negative")
    assert not [t for t in named(v) if " x " in t or "never negative" in t], str(v)


def test_a_wide_table_still_finds_the_product():
    """With more than 40 number columns an amount is tried with the 40 columns nearest to it in size, not with every
    pair of all of them. Half the lines are returns, so the price goes up and down with the amount in size only: taken
    with its sign, the amount has nothing to do with the price, and 50 other columns follow the amount more closely."""
    def wide(day, seed, n=800, extra=50):
        rng = np.random.default_rng(seed)
        qty = rng.integers(1, 21, n) * np.where(rng.random(n) < 0.5, -1, 1)
        price = rng.gamma(2.0, 15.0, n).round(2) + 0.5
        amount = (qty * price).round(2)
        d = {"at": pd.Timestamp(day) + pd.to_timedelta(rng.integers(0, 86400, n), unit="s")}
        for i in range(extra):
            d["m%02d" % i] = (0.5 * amount + rng.normal(0.0, 400.0, n)).round(2)
            if i == extra // 2:
                d.update(qty=qty, price=price, amount=amount)
        return pd.DataFrame(d)
    assert wide(DAY, 0).shape[1] > R.MAX_FACTORS + 10
    g = Gate.fit([(d, wide(d, i)) for i, d in enumerate(pd.date_range("2024-01-01", periods=12))],
                 add=["product"], skip=EVERY_OTHER, kinds={"qty": "numeric"})
    assert texts(g) == ["amount = qty x price"]
