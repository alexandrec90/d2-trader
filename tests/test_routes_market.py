"""The Market page: values, one item in depth, affordable discounts, deals and rates."""

import re
from dataclasses import replace
from datetime import date, timedelta

import pytest
from starlette.requests import Request

from d2_trader.config import Settings
from d2_trader.currency import GOODS_BY_FAMILY, SEED_RATES
from d2_trader.deals import Estimate
from d2_trader.goods import GoodsFit, Sale, fit_goods
from d2_trader.markets import MarketKey
from d2_trader.models import CurrencyRate, Listing, utcnow
from d2_trader.rune_model import RuneFit, Trade, fit_runes
from d2_trader.services.catalog import get_or_create_market
from d2_trader.services.goods_values import goods_item
from d2_trader.services.holdings import save_holdings
from d2_trader.services.offers import not_mine, open_offers, valuation_rates
from d2_trader.services.pricing import store_listings
from d2_trader.services.rates import set_manual_rate
from d2_trader.services.calendar import current_state
from d2_trader.services.rune_values import Ask, RuneAsks, measured_markets, rune_item
from d2_trader.services.snapshots import save_snapshot
from d2_trader.sources.types import ParsedListing
from d2_trader.web import routes_market
from d2_trader.web.routes_market import (
    CHARTED,
    REPLACED,
    PageAsk,
    Series,
    ValueGroup,
    check_deal,
    chosen_offers,
    estimates,
    hours_label,
    market_page,
    market_query,
    moved,
    offers_context,
    page_ask,
    page_market,
    series,
    series_chart,
    value_groups,
)

DEEP = "deep worldstone shard"
START = date(2026, 11, 14)


def fits(trades=5):
    runes = fit_runes(
        [Trade(START + timedelta(days=n), "lo", 1, (("ist", 5.0),)) for n in range(3)],
        SEED_RATES,
        until=START + timedelta(days=2),
    )
    sales = [Sale("ist", START + timedelta(days=n % 3), 1, [[[DEEP, 20.0]]]) for n in range(trades)]
    return runes, fit_goods(sales, runes.paths, until=START + timedelta(days=2))


# --- routing ------------------------------------------------------------------------


def test_the_page_and_the_replaced_tabs_are_routed():
    bound = {(m, r.path): r.endpoint for r in routes_market.router.routes for m in r.methods}
    assert bound == {
        ("GET", "/market"): market_page,
        **{("GET", old): moved for old in ("/runes", "/trade-up", "/currencies", "/rates")},
    }
    assert set(REPLACED) == {"/runes", "/trade-up", "/currencies", "/rates"}


def test_a_replaced_tab_moves_here_with_its_query():
    def request(path, query=b""):
        scope = {"type": "http", "method": "GET", "path": path, "query_string": query}
        return Request({**scope, "headers": [], "server": ("x", 80), "scheme": "http"})

    plain = moved(request("/runes"))
    assert plain.status_code == 308 and plain.headers["location"] == "/market"
    kept = moved(request("/currencies", b"mode=hardcore&give=1+ist"))
    assert kept.headers["location"] == "/market?mode=hardcore&give=1+ist"


@pytest.mark.parametrize("old", ["/runes", "/trade-up", "/currencies", "/rates"])
async def test_an_old_bookmark_still_lands_on_its_market(client, old):
    response = await client.get(f"{old}?mode=hardcore&ladder=false")
    assert response.status_code == 308
    assert response.headers["location"] == "/market?mode=hardcore&ladder=false"


# --- the market and the rest of the query --------------------------------------------


def test_a_market_is_spelled_as_the_pages_query():
    query = market_query(MarketKey("PC", "hardcore", False, "lod"))
    assert query == "platform=PC&mode=hardcore&ladder=false&version=lod"


def test_a_bad_market_is_replaced_part_by_part():
    assert page_market() == MarketKey()
    assert page_market(mode="nonsense", ladder=False) == MarketKey(ladder=False)
    assert page_market(platform="xbox", version="lod") == MarketKey("xbox", game_version="lod")


def test_the_picked_item_is_read_as_a_currency_key():
    assert page_ask(item="  Perfect Amethyst ") == PageAsk("perfect amethyst")
    assert page_ask(show_all=True, give="2 pul", get="ist") == PageAsk("", True, "2 pul", "ist")


def test_a_poll_interval_reads_as_a_span():
    assert hours_label(1) == "hour"
    assert hours_label(12) == "12 hours"


def test_rune_trades_and_asks_are_fetched_hourly_unless_configured():
    assert Settings(database_url="postgresql://x").rates_poll_hours == 1


def test_goods_are_fetched_less_often_than_runes_unless_configured():
    settings = Settings(database_url="postgresql://x")
    assert settings.goods_poll_hours == 3 > settings.rates_poll_hours


def test_runes_are_listed_most_valuable_first():
    assert CHARTED[0] == "zod" and CHARTED[-1] == "pul"
    assert CHARTED.index("ber") < CHARTED.index("lo") < CHARTED.index("ist")


# --- series and the values table ------------------------------------------------------


def test_a_rune_and_a_traded_good_each_have_a_series():
    runes, goods = fits()
    lo = series("lo", runes, goods)
    assert isinstance(lo, Series)
    assert (lo.name, lo.kind, lo.direct, lo.few) == ("Lo", "rune", 3, False)
    assert lo.today == runes.paths["lo"][-1]
    deep = series(DEEP, runes, goods)
    assert (deep.name, deep.kind, deep.direct, deep.few) == (
        "Deep Worldstone Shard",
        "good",
        5,
        False,
    )


def test_a_thinly_traded_good_says_so():
    runes, goods = fits(trades=2)
    assert series(DEEP, runes, goods).few


@pytest.mark.parametrize("key", ["mystery", "el", "key of hate"])
def test_what_has_no_series_has_none(key):
    """Unknown; a rune Traderie is not asked about; a good with no trades."""
    runes, goods = fits()
    assert series(key, runes, goods) is None


def test_without_a_ber_value_no_rune_has_a_series():
    assert series("lo", RuneFit({}, {}, 0), GoodsFit()) is None


def test_values_list_the_runes_then_each_family_naming_the_untraded():
    runes, goods = fits()
    groups = value_groups(runes, goods)
    assert all(isinstance(g, ValueGroup) for g in groups)
    assert [g.title for g in groups] == ["Runes", *GOODS_BY_FAMILY]
    assert [s.key for s in groups[0].rows] == CHARTED
    shards = groups[1]
    assert [s.key for s in shards.rows] == [DEEP]
    assert len(shards.untraded) == len(GOODS_BY_FAMILY[shards.title]) - 1


def test_with_no_trades_the_runes_group_is_empty():
    groups = value_groups(RuneFit({}, {}, 0), GoodsFit())
    assert groups[0].rows == [] and groups[0].title == "Runes"


def test_the_chosen_series_is_charted_a_good_by_how_many_an_ist_buys():
    runes, goods = fits()
    good = series_chart(series(DEEP, runes, goods), runes, [], utcnow())
    assert good is not None and "20 per Ist" in good.data
    assert series_chart(series("lo", runes, goods), runes, [], utcnow()) is not None


# --- valuing and deals -------------------------------------------------------------------


async def test_only_measured_goods_have_a_value(session):
    runes, goods = fits()
    assert (await valuation_rates(session, runes, goods))[DEEP] == pytest.approx(0.05, rel=0.05)
    _, few = fits(trades=2)
    assert DEEP not in await valuation_rates(session, runes, few)


async def test_asks_are_valued_at_the_model_unless_a_rate_is_pinned(session):
    trades = [Trade(START + timedelta(days=n), "lo", 1, (("ist", 7.0),)) for n in range(3)]
    fit = fit_runes(trades, SEED_RATES, until=START + timedelta(days=2))
    assert (await valuation_rates(session, fit))["lo"] == pytest.approx(7, rel=0.02)
    await set_manual_rate(session, "lo", 3.0)
    await session.flush()
    assert (await valuation_rates(session, fit))["lo"] == 3.0


async def test_a_pinned_good_keeps_the_pin_with_no_interval(session):
    runes, goods = fits()
    await set_manual_rate(session, DEEP, 0.1)
    await session.flush()
    found = estimates(runes, goods, await valuation_rates(session, runes, goods))
    assert found[DEEP] == Estimate(0.1, 0.1, 0.1)
    assert found["lo"].low < found["lo"].value < found["lo"].high


async def test_with_no_trades_nothing_is_estimated(session):
    runes, goods = RuneFit({}, {}, 0), GoodsFit()
    assert estimates(runes, goods, await valuation_rates(session, runes, goods)) == {}


async def test_an_empty_market_has_no_offers_and_cannot_judge_a_deal(session, settings):
    ask = PageAsk(item="ber", give="1 ber", get="12 ist")
    found = await offers_context(session, MarketKey(), settings, ask, utcnow())
    assert found["asks"] == {} and found["discounts"] == []
    assert found["ber"] is None and found["chart"] is None
    assert found["deal"] is None and found["deal_error"]


def test_a_deal_is_checked_only_once_typed():
    values = {"ist": Estimate(1, 1, 1), DEEP: Estimate(0.05, 0.04, 0.06)}
    assert check_deal("", "  ", values) == (None, None)
    deal, error = check_deal("14 deep shards", "1 ist", values)
    assert error is None and deal.verdict == "good"
    assert check_deal("2 nonsense", "ist", values)[1]


def test_the_operators_own_offers_are_left_out_whatever_the_case():
    mine, upper, theirs, unread = (
        Listing(attrs={"poster": "rakanishoes"}),
        Listing(attrs={"poster": "RakaniShoes"}),
        Listing(attrs={"poster": "Larzuk001"}),
        Listing(attrs={}),
    )
    rows = [("lo", mine), ("lo", upper), ("lo", theirs), ("ist", unread)]
    assert not_mine(rows, "rakanishoes") == [("lo", theirs), ("ist", unread)]


def test_no_username_keeps_every_offer():
    rows = [("lo", Listing(attrs={"poster": "rakanishoes"})), ("lo", Listing(attrs=None))]
    assert not_mine(rows, "") == rows
    assert not_mine(rows, "  ") == rows


async def test_measured_markets_put_the_default_first(session):
    hardcore = await get_or_create_market(session, MarketKey(mode="hardcore"))
    session.add(CurrencyRate(market_id=hardcore.id, currency="lo", value_ist=5, source="derived"))
    await session.flush()
    assert await measured_markets(session) == [MarketKey(), MarketKey(mode="hardcore")]


async def store_market(session, make_listing, now):
    ist, lo = await rune_item(session, "ist"), await rune_item(session, "lo")
    deep = await goods_item(session, DEEP)
    lo_sales = [make_listing(f"l{n}", 5.0, observed_at=now) for n in range(5)]
    await store_listings(session, lo.id, lo_sales, now)
    sold = [make_listing(f"d{n}", 20.0, DEEP, observed_at=now) for n in range(6)]
    await store_listings(session, ist.id, sold, now)
    asks = [make_listing("rune-ask", 18.0, DEEP, kind="ask", observed_at=now)]
    await store_listings(session, ist.id, asks, now)
    good_ask = [make_listing("good-ask", 1.0, kind="ask", quantity=25, observed_at=now)]
    await store_listings(session, deep.id, good_ask, now)


async def test_offers_are_open_as_of_each_kinds_own_job(session, settings, make_listing):
    now = utcnow()
    await store_market(session, make_listing, now - timedelta(hours=3))
    found = await open_offers(session, MarketKey(), settings, now)
    assert [row.external_id for _, row in found] == ["good-ask"]


async def test_an_offer_posted_beyond_the_max_age_is_not_open(session, settings, make_listing):
    now = utcnow()
    deep = await goods_item(session, DEEP)
    posted = now - timedelta(hours=settings.listing_max_age_hours, minutes=1)
    stale = make_listing("old-ask", 1.0, kind="ask", quantity=25, observed_at=posted)
    fresh = make_listing("new-ask", 1.0, kind="ask", quantity=25, observed_at=now)
    await store_listings(session, deep.id, [stale, fresh], now)
    found = await open_offers(session, MarketKey(), settings, now)
    assert [row.external_id for _, row in found] == ["new-ask"]


async def test_a_wrong_deal_still_shows_the_picked_items_offers(session, settings, make_listing):
    now = utcnow()
    await store_market(session, make_listing, now)
    ask = PageAsk(item=DEEP, give="2 nonsense", get="1 ist")
    found = await offers_context(session, MarketKey(), settings, ask, now)
    assert found["chosen"] is not None and found["chosen"].key == DEEP
    assert found["deal"] is None and found["deal_error"]
    assert DEEP in found["asks"] and found["others"]


# --- the page --------------------------------------------------------------------------


async def test_the_empty_page_says_how_to_start_and_lists_every_family(client):
    page = (await client.get("/market")).text
    assert "No rune trades stored" in page
    assert "collects them every hour;" in page
    assert all(name in page for name in GOODS_BY_FAMILY)
    assert 'href="/market"' in page and 'href="/holdings"' in page  # In the navigation.
    assert "Pick a rune or currency" in page


async def test_a_page_reads_its_market_from_the_query(client):
    page = (await client.get("/market?mode=hardcore&ladder=false&version=nonsense")).text
    # A bad part is replaced by its default, the rest kept.
    assert f"{MarketKey(mode='hardcore', ladder=False).label} · from" in page


async def test_a_bad_market_falls_back_to_the_default(client):
    page = (await client.get("/market?mode=nonsense&version=nope")).text
    assert MarketKey().label in page


async def store_lo_sales(sessions, extra=()):
    now = utcnow()
    sales = [
        ParsedListing("traderie", f"t{n}", "sold", MarketKey(), [[("ist", 6.0)]], at)
        for n, at in enumerate([now, now - timedelta(days=1), now - timedelta(days=2)])
    ]
    async with sessions() as session:
        lo = await rune_item(session, "lo")
        await store_listings(session, lo.id, [*sales, *extra], now)
        await session.commit()


async def test_values_are_listed_and_a_picked_one_is_charted(client, sessions):
    await store_lo_sales(sessions)
    page = (await client.get("/market")).text
    assert "from 3 rune-for-rune trades" in page
    assert "data-chart" not in page  # Nothing picked, and no forum gold measured.
    assert 'item=lo#detail">Lo</a>' in page
    picked = (await client.get("/market?item=lo")).text
    assert picked.count("data-chart") == 1
    assert "3 trades name it" in picked
    assert re.search(r'<tr class="chosen">\s*<td><a [^>]*aria-current="true">Lo</a>', picked)


async def test_the_page_shows_the_rates_jobs_kept_fits(client, sessions):
    """No trades are stored: the values can only have come from the kept fits."""
    now = utcnow()
    runes, goods = fits()
    async with sessions() as session:
        _, seasons = await current_state(session, now)
        market = await get_or_create_market(session, MarketKey())
        kept = replace(runes, trades=4321)
        await save_snapshot(session, market.id, True, seasons, now, (kept, goods))
        await session.commit()
    page = (await client.get("/market")).text
    assert "from 4321 rune-for-rune trades" in page


async def test_an_unknown_item_charts_nothing(client, sessions):
    await store_lo_sales(sessions)
    page = (await client.get("/market?item=nonsense")).text
    assert "data-chart" not in page and "Pick a rune or currency" in page


async def test_a_picked_rune_lists_its_cheapest_open_offers(client, sessions):
    now = utcnow()
    asks = [
        ParsedListing("traderie", f"a{n}", "ask", MarketKey(), [[("ist", v)]], now)
        for n, v in enumerate([7.0, 6.5, 6.0])
    ]
    await store_lo_sales(sessions, asks)
    page = (await client.get("/market?item=lo")).text
    assert "Cheapest 3 offers" in page
    start = page.index('<table class="asks">')
    table = page[start : page.index("</table>", start)]
    assert re.findall(r"<td>([\d.]+ Ist)</td>", table) == ["6 Ist", "6.5 Ist", "7 Ist"]
    assert "+8%" in page  # 6.5 Ist against a Lo estimated at 6.
    assert "Runes are fetched every hour" in page


async def test_a_picked_rune_lists_what_people_who_want_another_rune_pay(client, sessions):
    now = utcnow()
    bid = ParsedListing("traderie", "b", "bid", MarketKey(), [[("lo", 1.0)]], now, quantity=5)
    async with sessions() as session:
        ist = await rune_item(session, "ist")
        await store_listings(session, ist.id, [bid], now)
        await session.commit()
    await store_lo_sales(sessions)
    page = (await client.get("/market?item=lo")).text
    assert "Cheapest 1 offers" in page
    assert re.search(r"<td>5 Ist for 1 Lo <span", page)
    assert "they want" in page


async def test_a_picked_good_is_valued_and_a_deal_judged(client, sessions, make_listing):
    now = utcnow()
    async with sessions() as session:
        await store_market(session, make_listing, now)
        await session.commit()
    query = "item=deep+worldstone+shard&give=14+deep+shards&get=an+ist"
    page = (await client.get(f"/market?{query}")).text
    assert "Deep Worldstone Shard" in page and "20 per Ist" in page
    assert "95% CI" in page and "6 trades name it" in page
    assert "Good deal" in page and "Break-even is 20 Deep Worldstone Shard" in page
    assert "-20%" in page  # 25 for an Ist, against 20.
    assert 'name="item" value="deep worldstone shard"' in page  # The check keeps the pick.


async def test_the_page_says_what_is_wrong_with_a_deal(client):
    page = (await client.get("/market?give=20+worldstone+shards&get=ist")).text
    assert "could be Deep Worldstone Shard" in page


async def test_a_rune_on_sale_for_a_good_is_ranked_under_that_rune(client, sessions, make_listing):
    now = utcnow()
    async with sessions() as session:
        await store_market(session, make_listing, now)
        await session.commit()
    page = (await client.get("/market?item=ist")).text
    assert "18 Deep Worldstone Shard" in page and "-10%" in page


# --- the picked item's offers, affordable first ---------------------------------------------


def offers(*values):
    return RuneAsks(
        [Ask(Listing(alternatives=[[["ist", v]]], quantity=1), v) for v in values], 0, None
    )


def test_with_nothing_held_the_cheapest_ten_are_the_only_list():
    affordable, others = chosen_offers(offers(*range(1, 15)), {})
    assert affordable == [] and [a.value for a in others] == list(range(1, 11))


def test_with_holdings_the_affordable_ten_come_first_then_ten_more():
    affordable, others = chosen_offers(offers(*range(1, 30)), {"ist": 12})
    assert [a.value for a in affordable] == list(range(1, 11))
    assert [a.value for a in others] == list(range(11, 21))


def test_an_item_with_no_offers_lists_nothing():
    assert chosen_offers(None, {"ist": 5}) == ([], [])


def offer_tables(page):
    """Each offers table of the detail card: its caption, and the prices it lists."""
    tables = re.findall(r'<table class="asks">(.*?)</table>', page, flags=re.S)
    return [
        (re.search(r"<caption[^>]*>([^<]*)", t).group(1), re.findall(r"<td>([\d.]+ Ist)</td>", t))
        for t in tables
    ]


async def store_lo_asks(sessions, prices):
    now = utcnow()
    asks = [
        ParsedListing("traderie", f"a{n}", "ask", MarketKey(), [[("ist", v)]], now)
        for n, v in enumerate(prices)
    ]
    await store_lo_sales(sessions, asks)


async def test_with_holdings_the_cheapest_affordable_offers_are_listed_first(client, sessions):
    await store_lo_asks(sessions, [5.0, 5.5, 6.0, 6.5, 7.0])
    await hold(sessions, {"ist": 6})
    page = (await client.get("/market?item=lo")).text
    [(mine, affordable), (rest, others)] = offer_tables(page)
    assert mine.startswith("Cheapest 3 your holdings can pay for")
    assert affordable == ["5 Ist", "5.5 Ist", "6 Ist"]
    assert rest.startswith("Cheapest 2 others, affordable or not")
    assert others == ["6.5 Ist", "7 Ist"]


async def test_holdings_too_small_for_any_offer_list_the_cheapest_all_the_same(client, sessions):
    await store_lo_asks(sessions, [5.0, 5.5])
    await hold(sessions, {"ist": 1})
    page = (await client.get("/market?item=lo")).text
    assert "No open offer can be paid from your saved" in page
    [(rest, others)] = offer_tables(page)
    assert rest.startswith("Cheapest 2 others") and others == ["5 Ist", "5.5 Ist"]


async def test_the_cheapest_of_several_prices_is_marked_with_its_value(client, sessions):
    """A Lo for "1 Ber or 6 Ist": the Ist is what the discount is measured by."""
    now = utcnow()
    either = ParsedListing(
        "traderie", "either", "ask", MarketKey(), [[("ber", 1.0)], [("ist", 6.0)]], now
    )
    await store_lo_sales(sessions, [either])
    page = (await client.get("/market?item=lo")).text
    assert re.search(
        r'1 Ber <span class="muted">or</span> <strong class="cheapest"[^>]*>6 Ist</strong> '
        r'<span class="muted">\(6 Ist\)</span>',
        page,
    )


# --- affordable discounts --------------------------------------------------------------


async def store_offers(sessions):
    """A Lo sold for 6 Ist, and three Lo asks: 15 Pul and 2 Vex (under), a Ber (over)."""
    now = utcnow()
    listings = [
        ParsedListing("traderie", "s", "sold", MarketKey(), [[("ist", 6.0)]], now),
        ParsedListing("traderie", "pul", "ask", MarketKey(), [[("pul", 15.0)]], now),
        ParsedListing("traderie", "vex", "ask", MarketKey(), [[("vex", 2.0)]], now),
        ParsedListing("traderie", "over", "ask", MarketKey(), [[("ber", 1.0)]], now),
    ]
    async with sessions() as session:
        lo = await rune_item(session, "lo")
        await store_listings(session, lo.id, listings, now)
        await session.commit()


async def hold(sessions, held):
    async with sessions() as session:
        await save_holdings(session, MarketKey(), held)
        await session.commit()


def discount_table(page):
    start = page.index('<table class="asks discounts">')
    return page[start : page.index("</table>", start)]


def paid(page):
    return re.findall(r"<td>1 Lo</td>\s*<td>([^<]+)</td>", discount_table(page))


async def test_with_nothing_held_every_discount_is_listed(client, sessions):
    await store_offers(sessions)
    page = (await client.get("/market")).text
    assert sorted(paid(page)) == ["15 Pul", "2 Vex"]
    assert "1 Ber" not in discount_table(page)
    assert "Mal and above" in page
    assert "save what you hold on the" in page


async def test_saved_holdings_keep_only_what_they_can_pay_for(client, sessions):
    await store_offers(sessions)
    await hold(sessions, {"pul": 15, "um": 10})
    page = (await client.get("/market")).text
    assert paid(page) == ["15 Pul"]
    assert "show every discount" in page
    every = (await client.get("/market?all=1")).text
    assert sorted(paid(every)) == ["15 Pul", "2 Vex"]
    assert "only what I can pay for" in every


async def test_holdings_too_small_for_any_offer_say_so(client, sessions):
    await store_offers(sessions)
    await hold(sessions, {"pul": 10})
    page = (await client.get("/market")).text
    assert '<table class="asks discounts">' not in page
    assert "that your holdings can pay for right now" in page


async def test_the_operators_own_offer_is_not_one_to_take(client, sessions):
    """The settings fixture keeps the default username, `rakanishoes`. The same offer from
    somebody else is listed, so it is the poster that hides it, not its price."""
    await store_offers(sessions)
    now = utcnow()
    offers = [
        ParsedListing(
            "traderie", who, "ask", MarketKey(), [[("um", 9.0)]], now, attrs={"poster": who}
        )
        for who in ("rakanishoes", "Larzuk001")
    ]
    async with sessions() as session:
        lo = await rune_item(session, "lo")
        await store_listings(session, lo.id, offers, now)
        await session.commit()
    page = (await client.get("/market")).text
    assert sorted(paid(page)) == ["15 Pul", "2 Vex", "9 Um"]
