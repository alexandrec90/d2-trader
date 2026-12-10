"""Rune values from stored rune sales, on real Postgres."""

from datetime import UTC, date, datetime, timedelta

import pytest

from d2_trader.markets import UNKNOWN_VERSION, MarketKey
from d2_trader.models import Item, Listing
from d2_trader.rune_model import RuneFit, Trade, fit_runes
from d2_trader.currency import SEED_RATES
from d2_trader.seasons import Season
from d2_trader.services.pricing import store_listings
from d2_trader.services.rune_values import (
    CHEAPEST,
    HIGH_RUNES,
    HISTORY_DAYS,
    Ask,
    Discount,
    RuneAsks,
    active_asks,
    ask_affordable,
    bait_floors,
    bid_offers,
    discounts,
    fit_market,
    lot_size,
    model_floor,
    offers_by_rune,
    priced_each,
    rank_asks,
    report,
    rune_item,
    rune_trades,
    sold_rows,
    split_affordable,
)
from d2_trader.sources.types import ParsedListing

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
S15 = Season(15, datetime(2026, 8, 1, tzinfo=UTC), datetime(2026, 11, 9, tzinfo=UTC), "seed")
S16 = Season(16, datetime(2026, 11, 13, tzinfo=UTC), None, "seed")
SEASONS = [S15, S16]
LADDER = MarketKey()


def sold(n, alternatives, at, market=LADDER, kind="sold", quantity=1):
    return ParsedListing("traderie", f"x{n}", kind, market, alternatives, at, quantity=quantity)


async def stored(session, rune, listings):
    item = await rune_item(session, rune)
    await store_listings(session, item.id, listings, NOW)
    return item


# --- the rune's catalog row -------------------------------------------------------


async def test_a_missing_rune_is_added_as_diablo2io_names_it(session):
    item = await rune_item(session, "lo", "3632079454")
    assert (item.name, item.category, item.traderie_id) == ("Lo", "misc", "3632079454")
    assert (await rune_item(session, "lo")).id == item.id


async def test_a_rune_already_in_the_catalog_is_reused_under_either_name(session):
    row = Item(name="Ber Rune", category="misc", traderie_id="keep")
    session.add(row)
    await session.flush()
    assert (await rune_item(session, "ber", "other")).id == row.id
    assert row.traderie_id == "keep"


# --- which sales are read ---------------------------------------------------------


async def test_only_this_markets_rune_sales_since_the_floor_are_read(session):
    recent = NOW - timedelta(days=2)
    await stored(
        session,
        "lo",
        [
            sold(1, [[("ist", 9.0)]], recent),
            sold(2, [[("ist", 9.0)]], recent, kind="ask"),  # Not a sale.
            sold(3, [[("ist", 9.0)]], NOW - timedelta(days=30)),  # Too old.
            sold(4, [[("ist", 9.0)]], recent, MarketKey(mode="hardcore")),
            sold(5, [[("ist", 9.0)]], recent, MarketKey(game_version=UNKNOWN_VERSION)),
            sold(6, [[("ohm", 2.0)], [("ist", 9.0)]], recent),  # Which was paid?
        ],
    )
    item = Item(name="Enigma", category="runewords")
    session.add(item)
    await session.flush()
    await store_listings(session, item.id, [sold(7, [[("ber", 1.0)]], recent)], NOW)
    trades = await rune_trades(session, LADDER, NOW - timedelta(days=7))
    assert sorted(t.paid for t in trades) == [(("ist", 9.0),), (("ist", 9.0),)]
    assert {t.rune for t in trades} == {"lo"}


def test_a_ladder_reads_from_its_season_start():
    assert model_floor(SEASONS, True, NOW) == S16.starts_at


def test_non_ladder_reads_from_the_last_transfer():
    assert model_floor(SEASONS, False, NOW) == S15.ends_at


def test_with_no_calendar_a_fixed_span_is_read():
    assert model_floor([], True, NOW) == NOW - timedelta(days=HISTORY_DAYS)


async def test_last_seasons_sales_never_value_this_seasons_lo(session):
    await stored(
        session,
        "lo",
        [sold(n, [[("ist", 30.0)]], S16.starts_at - timedelta(days=n + 1)) for n in range(10)]
        + [sold(n + 10, [[("ist", 8.0)]], NOW - timedelta(days=n)) for n in range(6)],
    )
    fit = await fit_market(session, LADDER, SEASONS, NOW)
    assert fit.paths["lo"][0].day == S16.starts_at.date()
    assert fit.today()["lo"] == pytest.approx(8, rel=0.05)


async def test_lo_is_valued_from_sales_of_other_runes(session):
    """Lo sold only for Ber; Ber sold for Ist. Lo still gets a value in Ist."""
    days = [NOW - timedelta(days=n) for n in range(6)]
    await stored(session, "lo", [sold(n, [[("ber", 0.5)]], at) for n, at in enumerate(days)])
    await stored(session, "ber", [sold(n + 10, [[("ist", 16.0)]], at) for n, at in enumerate(days)])
    fit = await fit_market(session, LADDER, SEASONS, NOW)
    assert fit.today()["lo"] == pytest.approx(8, rel=0.08)
    assert fit.direct["lo"] == 6


# --- the report -------------------------------------------------------------------


def test_the_report_says_when_there_is_nothing_yet():
    [line] = report(RuneFit({}, {}, 0), "lo", LADDER)
    assert "run rates" in line


def test_the_report_gives_today_with_its_interval_and_the_recent_days():
    start = date(2026, 11, 13)
    trades = [Trade(start + timedelta(days=n), "lo", 1, (("ist", 8.0),)) for n in range(8)]
    fit = fit_runes(trades, SEED_RATES, until=start + timedelta(days=7))
    lines = report(fit, "lo", LADDER, days=3)
    assert lines[0].startswith("Lo · PC · Softcore · Ladder · RotW · 2026-11-20")
    assert "8.00 Ist" in lines[1] and "95%" in lines[1] and "Ber" in lines[1]
    assert "8 name Lo" in lines[2]
    assert len(lines) == 5 + 3
    assert lines[-1].lstrip().startswith("2026-11-20")


# --- the cheapest asks ------------------------------------------------------------

RATES = {**SEED_RATES, "lo": 5.0, "ohm": 3.0, "ber": 14.0}


def ask(alternatives, quantity=1, seen=NOW):
    # `kind` has no default: a stored row always names it, and `discounts` reads it.
    return Listing(kind="ask", alternatives=alternatives, quantity=quantity, last_seen_at=seen)


def test_asks_are_ranked_cheapest_first_per_rune():
    rows = [("Lo", ask([[["ist", v]]])) for v in (6.0, 4.5, 5.0)] + [("Ber", ask([[["ist", 14]]]))]
    ranked = rank_asks(rows, RATES)
    assert [a.value for a in ranked["lo"].cheapest] == [4.5, 5.0, 6.0]
    assert [a.value for a in ranked["ber"].cheapest] == [14.0]
    assert isinstance(ranked["lo"], RuneAsks)
    assert all(isinstance(a, Ask) for a in ranked["lo"].cheapest)


def test_only_the_cheapest_ten_are_kept():
    rows = [("Lo", ask([[["ist", 5 + n / 10]]])) for n in range(15)]
    cheapest = rank_asks(rows, RATES)["lo"].cheapest
    assert len(cheapest) == CHEAPEST == 10
    assert cheapest[0].value == 5.0


def test_an_ask_is_worth_its_cheapest_alternative_per_rune_of_the_lot():
    """3 Lo for "2 Ber or 15 Ist": the seller takes 15 Ist, 5 Ist a Lo."""
    rows = [("Lo Rune", ask([[["ber", 2.0]], [["ist", 15.0]]], quantity=3))]
    assert rank_asks(rows, RATES)["lo"].cheapest[0].value == pytest.approx(5.0)


def test_bait_is_hidden_and_counted():
    rows = [("Lo", ask([[["ist", v]]])) for v in (5.0, 5.2, 4.9, 5.1, 5.3, 0.01)]
    ranked = rank_asks(rows, RATES)["lo"]
    assert ranked.hidden == 1
    assert min(a.value for a in ranked.cheapest) == 4.9


def test_an_ask_nothing_can_value_is_left_out():
    rows = [("Lo", ask([[["mystery charm", 1.0]]])), ("Lo", ask([[["ist", 5.0]]]))]
    assert len(rank_asks(rows, RATES)["lo"].cheapest) == 1


def test_a_runes_asks_say_when_they_were_last_seen():
    rows = [("Lo", ask([[["ist", 5.0]]], seen=NOW - timedelta(hours=h))) for h in (1, 3)]
    assert rank_asks(rows, RATES)["lo"].seen_at == NOW - timedelta(hours=1)


def bid(alternatives, quantity=1):
    return Listing(kind="bid", alternatives=alternatives, quantity=quantity, last_seen_at=NOW)


# --- what the holdings can take ------------------------------------------------------


def test_a_sellers_offer_is_affordable_if_any_price_is():
    offer = Ask(ask([[["ber", 1.0]], [["ist", 6.0]]]), 6.0)
    assert ask_affordable(offer, {"ist": 6})
    assert ask_affordable(offer, {"ber": 1})
    assert not ask_affordable(offer, {"ist": 5})


def test_a_buyers_offer_is_affordable_with_the_runes_they_want():
    """Wants 2 Ist, pays 5 Um: you hand over 2 Ist."""
    [(_, offer)] = bid_offers("ist", bid([[["um", 5.0]]], quantity=2), RATES)
    assert ask_affordable(offer, {"ist": 2})
    assert not ask_affordable(offer, {"ist": 1, "um": 5})


def priced(*values):
    return [Ask(ask([[["ist", v]]]), v) for v in values]


def test_the_affordable_cheapest_come_first_then_the_rest_without_repeats():
    asks = priced(*range(1, 26))
    affordable, others = split_affordable(asks, {"ist": 15})
    assert [a.value for a in affordable] == list(range(1, 11))
    assert [a.value for a in others] == list(range(11, 21))


def test_the_rest_keeps_cheaper_offers_the_holdings_cannot_pay():
    asks = priced(3, 4, 5, 6)
    affordable, others = split_affordable(asks, {"ist": 5}, limit=2)
    assert [a.value for a in affordable] == [3, 4]
    assert [a.value for a in others] == [5, 6]
    affordable, others = split_affordable(asks, {"ist": 1}, limit=2)
    assert affordable == []
    assert [a.value for a in others] == [3, 4]


def test_the_same_offer_twice_is_still_listed_once():
    """Two equal offers compare equal as values; each is its own offer all the same."""
    listing = ask([[["ist", 2.0]]])
    twins = [Ask(listing, 2.0), Ask(listing, 2.0)]
    affordable, others = split_affordable(twins, {"ist": 2}, limit=1)
    assert len(affordable) == 1 and len(others) == 1


def test_a_bid_is_an_offer_of_the_rune_it_pays_in():
    """Observed: wants 2 Ist, has 5 Um."""
    [(rune, offer)] = bid_offers("ist", bid([[["um", 5.0]]], quantity=2), RATES)
    assert (rune, offer.wanted, offer.offered) == ("um", "ist", [("um", 5.0)])
    assert offer.value == pytest.approx(0.4)


def test_a_bundle_is_offered_under_its_main_rune_at_the_bundles_discount():
    [(rune, offer)] = bid_offers("ber", bid([[["ohm", 1.0], ["lo", 5.0]]]), RATES)
    assert rune == "lo"
    assert offer.value / RATES["lo"] == pytest.approx(14 / 28)


def test_each_alternative_of_a_bid_is_its_own_offer():
    found = bid_offers("ber", bid([[["lo", 3.0]], [["ohm", 5.0]], [["lo", 4.0]]]), RATES)
    assert {rune: offer.value for rune, offer in found} == {"lo": 3.5, "ohm": 2.8}


@pytest.mark.parametrize(
    "paid", [[], [["jewel", 10.0], ["lo", 1.0]], [["ist", 1.0]], [["lo", 0.0]]]
)
def test_a_bid_that_offers_no_other_runes_is_left_out(paid):
    assert bid_offers("ist", bid([paid]), RATES) == []


def test_a_bid_paying_in_a_measured_good_is_an_offer_of_it():
    rates = {**RATES, "deep worldstone shard": 0.05}
    [(good, offer)] = bid_offers("ist", bid([[["deep worldstone shard", 25.0]]]), rates)
    assert good == "deep worldstone shard" and offer.value == pytest.approx(0.04)


def test_a_bid_paying_in_an_unmeasured_good_is_left_out():
    assert bid_offers("ist", bid([[["deep worldstone shard", 25.0]]]), RATES) == []


async def test_sold_rows_are_the_named_items_only(session):
    lo, ist = await rune_item(session, "lo"), await rune_item(session, "ist")
    await store_listings(session, lo.id, [sold(1, [[("ist", 5.0)]], NOW)], NOW)
    await store_listings(session, ist.id, [sold(2, [[("lo", 0.2)]], NOW)], NOW)
    rows = await sold_rows(session, LADDER, NOW - timedelta(days=1), ["lo"])
    assert [(name, row.external_id) for name, row in rows] == [("Lo", "x1")]


async def test_only_traderie_sales_value_the_runes(session):
    """A diablo2.io or d2jsp sale of a rune, in the same market, values nothing."""
    lo = await rune_item(session, "lo")
    listings = [
        ParsedListing(source, f"{source}-1", "sold", LADDER, [[("ist", 5.0)]], NOW)
        for source in ("traderie", "diablo2io", "d2jsp")
    ]
    await store_listings(session, lo.id, listings, NOW)
    rows = await sold_rows(session, LADDER, NOW - timedelta(days=1), ["lo"])
    assert [row.source for _, row in rows] == ["traderie"]
    trades = await rune_trades(session, LADDER, NOW - timedelta(days=1))
    assert len(trades) == 1


def test_a_bid_for_something_unvalued_is_left_out():
    assert bid_offers("mystery", bid([[["lo", 1.0]]]), RATES) == []


def test_asks_and_bids_are_ranked_together():
    rows = [("Lo", ask([[["ist", 4.5]]])), ("Ist", bid([[["lo", 1.0]]], quantity=4))]
    ranked = rank_asks(rows, RATES)
    assert [(a.value, a.wanted) for a in ranked["lo"].cheapest] == [(4.0, "ist"), (4.5, None)]
    assert "ist" not in ranked


def test_offers_by_rune_keeps_every_offer_rank_asks_ranks():
    rows = [("Lo", ask([[["ist", 4.5]]])), ("Ist", bid([[["lo", 1.0]]], quantity=4))]
    found = offers_by_rune(rows, RATES)
    assert sorted(a.value for a in found["lo"]) == [4.0, 4.5]


# --- discounts on Mal and above -----------------------------------------------------


def cut(rows, have=None, **kwargs):
    return [(d.get, d.pay) for d in discounts(rows, RATES, have, **kwargs)]


def test_a_seller_asking_under_the_estimate_is_a_discount():
    """Lo for 4 Ist: 4 Ist paid for a Lo worth 5."""
    [offer] = discounts([("Lo", ask([[["ist", 4.0]]]))], RATES)
    assert isinstance(offer, Discount)
    assert (offer.rune, offer.get, offer.pay) == ("lo", [("lo", 1.0)], [("ist", 4.0)])
    assert offer.ratio == pytest.approx(0.8)


def test_a_buyer_paying_a_high_rune_for_less_is_a_discount():
    """Wants 4 Ist, pays a Lo."""
    assert cut([("Ist", bid([[["lo", 1.0]]], quantity=4))]) == [([("lo", 1.0)], [("ist", 4.0)])]


def test_a_lot_is_received_whole():
    """2 Lo for 8 Ist."""
    assert cut([("Lo", ask([[["ist", 8.0]]], quantity=2))]) == [([("lo", 2.0)], [("ist", 8.0)])]


# --- a lot priced for each one --------------------------------------------------------

# Observed on Traderie: 2 Gul for Ist + Mal, meaning Ist + Mal for each Gul.
EACH_RATES = {**RATES, "ist": 1.0, "mal": 0.42, "gul": 1.0}
GUL_PAIR = ("Gul", ask([[["ist", 1.0], ["mal", 1.0]]], quantity=2))


def test_a_deep_cut_on_the_lot_that_is_a_fair_price_each_is_read_as_each():
    """Ist + Mal for the pair is 29% off; for each Gul it is 42% over."""
    assert priced_each("gul", GUL_PAIR[1], EACH_RATES)
    assert lot_size("gul", GUL_PAIR[1], EACH_RATES) == 1


@pytest.mark.parametrize(
    ("listing", "why"),
    [
        (ask([[["ist", 8.5]]], quantity=2), "15% off the lot is believable"),
        (ask([[["ist", 9.0]]], quantity=3), "40% off the lot, but 80% over for one"),
        (ask([[["ist", 3.0]]]), "one Lo: nothing to read two ways"),
        (bid([[["ist", 3.0]]], quantity=4), "a bid read per unit hides no discount"),
        (ask([[["mystery charm", 1.0]]], quantity=2), "nothing values the price"),
    ],
)
def test_otherwise_the_price_is_the_lots(listing, why):
    assert not priced_each("lo", listing, RATES), why
    assert lot_size("lo", listing, RATES) == max(listing.quantity, 1)


def test_a_rune_with_no_value_is_priced_for_the_lot():
    assert not priced_each("mystery", ask([[["ist", 1.0]]], quantity=2), RATES)


def test_an_ask_read_as_each_is_valued_and_marked_each():
    [offer] = offers_by_rune([GUL_PAIR], EACH_RATES)["gul"]
    assert offer.value == pytest.approx(1.42)
    assert offer.each


def test_an_ask_priced_for_the_lot_is_not_marked_each():
    [offer] = offers_by_rune([("Lo", ask([[["ist", 8.5]]], quantity=2))], RATES)["lo"]
    assert offer.value == pytest.approx(4.25)
    assert not offer.each


def test_an_ask_read_as_each_is_no_discount_when_one_costs_more():
    assert discounts([GUL_PAIR], EACH_RATES) == []


def test_an_ask_read_as_each_is_a_discount_on_one():
    """4 Lo for 3 Ist would be 85% off; 3 Ist for one Lo is still 40% off."""
    [offer] = discounts([("Lo", ask([[["ist", 3.0]]], quantity=4))], RATES)
    assert (offer.get, offer.pay) == ([("lo", 1.0)], [("ist", 3.0)])
    assert offer.ratio == pytest.approx(0.6)


def test_mal_is_the_lowest_rune_that_counts():
    """Mal for 2 Pul is 0.66 for 0.67, Um for 1 Pul 0.33 for 0.5: only Mal is high enough."""
    rows = [("Mal", ask([[["pul", 2.0]]])), ("Um", ask([[["pul", 1.0]]]))]
    assert cut(rows) == [([("mal", 1.0)], [("pul", 2.0)])]


@pytest.mark.parametrize(
    "rows",
    [
        [("Lo", ask([[["ist", 5.0]]]))],  # At the estimate, not under it.
        [("Lo", ask([[["ist", 6.0]]]))],  # Over it.
        [("Lo", ask([[["lo", 1.0]]]))],  # Pays in the rune it gets.
        [("Lo", ask([[]]))],  # Pays nothing anyone can read.
        [("Lo", ask([[["ist", 2.0], ["deep worldstone shard", 5.0]]]))],  # Unmeasured.
        [("Ist", bid([[["lo", 1.0], ["mystery charm", 1.0]]], quantity=4))],
        [("Ist", bid([[["perfect amethyst", 20.0]]], quantity=1))],  # No rune got.
        [("Lo", ask([[["ist", 0.0]]]))],
        [
            (
                "Lo",
                Listing(kind="sold", alternatives=[[["ist", 3.0]]], quantity=1, last_seen_at=NOW),
            )
        ],
    ],
)
def test_what_is_not_a_discount_on_a_high_rune_is_left_out(rows):
    assert cut(rows) == []


def test_a_bundle_is_judged_whole():
    """Ber for 1 Lo + 2 Ohm: 11 Ist for a Ber worth 14."""
    [offer] = discounts([("Ber", ask([[["lo", 1.0], ["ohm", 2.0]]]))], RATES)
    assert offer.ratio == pytest.approx(11 / 14)


def test_goods_may_ride_along_in_the_payment():
    """Lo for 4 Ist + 2 Perfect Amethyst: 4.06 Ist for 5."""
    [offer] = discounts([("Lo", ask([[["ist", 4.0], ["perfect amethyst", 2.0]]]))], RATES)
    assert offer.pay == [("ist", 4.0), ("perfect amethyst", 2.0)]
    assert offer.ratio == pytest.approx(4.06 / 5)


def test_a_good_counts_once_it_is_measured():
    rows = [("Lo", ask([[["ist", 3.0], ["deep worldstone shard", 5.0]]]))]
    [offer] = discounts(rows, {**RATES, "deep worldstone shard": 0.05})
    assert offer.ratio == pytest.approx(3.25 / 5)


def test_goods_may_come_with_the_high_rune():
    """Wants 4 Ist, pays a Lo and a Perfect Amethyst."""
    rows = [("Ist", bid([[["lo", 1.0], ["perfect amethyst", 1.0]]], quantity=4))]
    [offer] = discounts(rows, RATES)
    assert offer.rune == "lo"
    assert offer.ratio == pytest.approx(4 / 5.03)


def test_holdings_must_cover_the_goods_too():
    rows = [("Lo", ask([[["ist", 4.0], ["perfect amethyst", 2.0]]]))]
    assert cut(rows, {"ist": 15}) == []
    assert cut(rows, {"ist": 15, "perfect amethyst": 1}) == []
    assert len(cut(rows, {"ist": 15, "perfect amethyst": 2})) == 1


def test_each_alternative_is_its_own_discount():
    """Lo for "4 Ist or 12 Pul or 1 Ber"."""
    rows = [("Lo", ask([[["ist", 4.0]], [["pul", 12.0]], [["ber", 1.0]]]))]
    assert cut(rows) == [([("lo", 1.0)], [("pul", 12.0)]), ([("lo", 1.0)], [("ist", 4.0)])]


def test_holdings_keep_only_what_they_can_pay_for():
    rows = [
        ("Lo", ask([[["ist", 4.0]]])),
        ("Ohm", ask([[["vex", 1.0]]])),
    ]
    assert cut(rows, {"ist": 4}) == [([("lo", 1.0)], [("ist", 4.0)])]
    assert cut(rows, {"vex": 1, "ist": 3}) == [([("ohm", 1.0)], [("vex", 1.0)])]
    assert cut(rows, {}) == []


def test_a_buyers_wanted_runes_must_be_held_too():
    rows = [("Ist", bid([[["lo", 1.0]]], quantity=4))]
    assert cut(rows, {"ist": 3}) == []
    assert len(cut(rows, {"ist": 4})) == 1


def test_bait_is_not_a_discount():
    rows = [("Lo", ask([[["ist", v]]])) for v in (4.5, 4.7, 4.4, 4.6, 4.8)]
    rows.append(("Lo", ask([[["el", 1.0]]])))
    assert bait_floors(rows, RATES)["lo"] == 4.4
    found = discounts(rows, RATES)
    assert [d.pay[0][1] for d in found] == [4.4, 4.5, 4.6, 4.7, 4.8]


def test_discounts_are_deepest_first_then_highest_rune_and_capped():
    rows = [
        ("Mal", ask([[["pul", 2.0]]])),  # 0.99
        ("Lo", ask([[["ist", 2.5]]])),  # 0.5
        ("Ber", ask([[["ist", 7.0]]])),  # 0.5, and a higher rune
        ("Ohm", ask([[["ist", 2.7]]])),  # 0.9
    ]
    assert [d.rune for d in discounts(rows, RATES)] == ["ber", "lo", "ohm", "mal"]
    assert [d.rune for d in discounts(rows, RATES, limit=1)] == ["ber"]


def test_a_rune_the_rates_lack_is_left_out():
    assert cut([("Lo", ask([[["ist", 4.0]]]))]) != []
    assert discounts([("Lo", ask([[["ist", 4.0]]]))], {"ist": 1.0}) == []


def test_high_runes_run_from_mal_to_zod():
    assert HIGH_RUNES == {
        "mal",
        "ist",
        "gul",
        "vex",
        "ohm",
        "lo",
        "sur",
        "ber",
        "jah",
        "cham",
        "zod",
    }


async def test_an_open_bid_is_active(session):
    ist = await rune_item(session, "ist")
    await store_listings(session, ist.id, [sold(1, [[("lo", 1.0)]], NOW, kind="bid")], NOW)
    found = await active_asks(session, LADDER, NOW - timedelta(hours=13))
    assert [(name, row.kind) for name, row in found] == [("Ist", "bid")]


async def test_only_traderie_offers_are_active(session):
    lo = await rune_item(session, "lo")
    listings = [
        ParsedListing(source, f"{source}-1", "ask", LADDER, [[("ist", 5.0)]], NOW)
        for source in ("traderie", "d2jsp")
    ]
    await store_listings(session, lo.id, listings, NOW)
    found = await active_asks(session, LADDER, NOW - timedelta(hours=13))
    assert [row.source for _, row in found] == ["traderie"]


async def test_only_asks_still_seen_in_this_market_are_active(session):
    lo = await rune_item(session, "lo")
    await store_listings(session, lo.id, [sold(1, [[("ist", 5.0)]], NOW, kind="ask")], NOW)
    await store_listings(session, lo.id, [sold(2, [[("ist", 4.0)]], NOW)], NOW)  # A sale.
    hardcore = sold(3, [[("ist", 4.0)]], NOW, MarketKey(mode="hardcore"), kind="ask")
    await store_listings(session, lo.id, [hardcore], NOW)
    gone = sold(4, [[("ist", 4.0)]], NOW, kind="ask")
    await store_listings(session, lo.id, [gone], NOW - timedelta(hours=30))
    found = await active_asks(session, LADDER, NOW - timedelta(hours=13))
    assert [(name, row.external_id) for name, row in found] == [("Lo", "x1")]


async def test_an_ask_still_up_but_posted_too_long_ago_is_not_active(session):
    """Regression: a Traderie ask posted 271 days ago, still up, was listed as an offer."""
    lo = await rune_item(session, "lo")
    fresh = sold(1, [[("ist", 5.0)]], NOW - timedelta(hours=2), kind="ask")
    ancient = sold(2, [[("ist", 4.0)]], NOW - timedelta(days=271), kind="ask")
    await store_listings(session, lo.id, [fresh, ancient], NOW)
    posted_since = NOW - timedelta(hours=24)
    found = await active_asks(session, LADDER, NOW - timedelta(hours=1), posted_since=posted_since)
    assert [row.external_id for _, row in found] == ["x1"]
    # Without a posting floor, both are still up.
    everything = await active_asks(session, LADDER, NOW - timedelta(hours=1))
    assert sorted(row.external_id for _, row in everything) == ["x1", "x2"]
