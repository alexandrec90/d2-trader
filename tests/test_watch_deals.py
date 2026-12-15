"""Watch deals: an open ask on a watched item well under its estimated price notifies."""

from datetime import UTC, datetime, timedelta

import pytest_asyncio
from sqlalchemy import select

from conftest import NOW
from d2_trader.currency import SEED_RATES
from d2_trader.forum_gold import Valuation
from d2_trader.models import Listing, Notification, Watchlist
from d2_trader.services.calendar import current_state, ensure_seed_seasons
from d2_trader.services.holdings import save_holdings
from d2_trader.services.pricing import store_listings, valued
from d2_trader.services.watch import (
    WatchDeal,
    add_watch,
    deal_message,
    enabled_watches,
    evaluate_all,
    send_watch_deals,
    view_for,
    watch_deals,
)

POSTED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
GAP = datetime(2026, 11, 11, tzinfo=UTC)


def offer(value: float, listing_id: int = 1) -> tuple[Listing, float]:
    return Listing(id=listing_id, observed_at=POSTED), value


def ids(deals: list[WatchDeal]) -> list[int]:
    return [d.listing.id for d in deals]


# --- judging -------------------------------------------------------------------------


def test_an_ask_ten_percent_under_the_estimate_is_a_deal():
    assert ids(watch_deals([offer(9.0)], [], 10.0, 0.10)) == [1]


def test_an_ask_just_short_of_the_discount_is_not():
    assert watch_deals([offer(9.1)], [], 10.0, 0.10) == []


def test_the_discount_is_the_callers():
    assert ids(watch_deals([offer(9.1)], [], 10.0, 0.05)) == [1]


def test_with_no_estimate_nothing_is_a_deal():
    assert watch_deals([offer(1.0)], [10.0] * 6, None, 0.10) == []


def test_a_bait_ask_far_under_the_sales_is_never_a_deal():
    """One ask alone cannot be called bait, but this season's sales can call it that."""
    sold = [10.0] * 6
    assert ids(watch_deals([offer(0.1, 1), offer(8.0, 2)], sold, 10.0, 0.10)) == [2]


def test_the_cheapest_deal_comes_first():
    deals = watch_deals([offer(8.5, 1), offer(7.5, 2), offer(12.0, 3)], [], 10.0, 0.10)
    assert ids(deals) == [2, 1]


def test_valued_leaves_out_a_listing_nothing_can_value():
    known = Listing(kind="ask", alternatives=[[["ist", 2.0]]], quantity=1, observed_at=NOW)
    unknown = Listing(kind="ask", alternatives=[[["mystery", 2.0]]], quantity=1, observed_at=NOW)
    assert valued([known, unknown], Valuation(dict(SEED_RATES))) == [(known, 2.0)]


def test_a_deal_reads_its_discount_and_has_one_key_until_edited():
    [deal] = watch_deals([offer(7.5, 4)], [], 10.0, 0.10)
    assert round(deal.discount, 2) == 0.25
    assert deal.key == "watch-deal:4:20261201T0930"
    edited = Listing(id=4, observed_at=POSTED + timedelta(hours=1))
    assert WatchDeal(edited, 7.5, 10.0).key != deal.key


# --- sending -------------------------------------------------------------------------


@pytest_asyncio.fixture
async def watch(session, item, market):
    await ensure_seed_seasons(session)
    watchlist = Watchlist(name="Shopping")
    session.add(watchlist)
    await session.flush()
    return await add_watch(session, watchlist.id, item.id, market, None)


async def priced(session, item, make_listing, at=NOW):
    """Six sales at 5 Ist: an estimate near 5 Ist."""
    sales = [make_listing(f"s{i}", 5, observed_at=at) for i in range(6)]
    await store_listings(session, item.id, sales, at)


async def asking(session, item, make_listing, price, name="a1", at=NOW, **fields):
    ask = make_listing(name, price, kind="ask", observed_at=at, **fields)
    await store_listings(session, item.id, [ask], at)


async def sent(session) -> list[Notification]:
    query = select(Notification).where(Notification.kind == "watch_deal")
    return list((await session.execute(query)).scalars())


async def test_a_cheap_ask_on_a_watch_notifies_once(session, settings, watch, item, make_listing):
    """No alert rule is needed: being on a watchlist is enough."""
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4, url="https://traderie.example/l/1")
    assert await evaluate_all(session, settings, NOW) == 1
    assert await evaluate_all(session, settings, NOW + timedelta(minutes=5)) == 0
    [row] = await sent(session)
    assert row.title.startswith("Test Crest ") and row.title.endswith("% under estimate")
    assert "PC · Softcore · Ladder · RotW" in row.body
    assert row.url is not None and row.url.startswith("/listings/")


async def test_an_ask_near_the_estimate_is_quiet(session, settings, watch, item, make_listing):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4.9)
    assert await evaluate_all(session, settings, NOW) == 0


async def test_an_ask_with_no_page_links_to_the_watch(session, settings, watch, item, make_listing):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    await evaluate_all(session, settings, NOW)
    [row] = await sent(session)
    assert row.url == f"/watch/{watch.id}"


async def test_my_own_ask_is_not_a_deal(session, settings, watch, item, make_listing):
    await priced(session, item, make_listing)
    poster = settings.traderie_username.upper()
    await asking(session, item, make_listing, 4, attrs={"poster": poster})
    assert await evaluate_all(session, settings, NOW) == 0


async def test_a_pasted_ask_is_not_a_deal(session, settings, watch, item, make_listing):
    """Nothing says a pasted ask is still up, so nothing links to it."""
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4, source="paste")
    assert await evaluate_all(session, settings, NOW) == 0


async def test_switched_off_sends_nothing(session, settings, watch, item, make_listing):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    off = settings.model_copy(update={"watch_deals_enabled": False})
    assert await evaluate_all(session, off, NOW) == 0


async def test_ladder_deals_stay_quiet_between_seasons(
    session, settings, watch, item, make_listing
):
    """Leftover asks are cheap between seasons, and that must not look like a bargain."""
    before = GAP - timedelta(hours=1)
    await priced(session, item, make_listing, before)
    await asking(session, item, make_listing, 4, at=before)
    assert await evaluate_all(session, settings, GAP) == 0


async def test_deal_message_names_the_discount_and_links_through_the_dashboard(session, watch):
    [loaded] = await enabled_watches(session)
    paged = Listing(id=7, url="https://traderie.example/l/7", observed_at=POSTED)
    message = deal_message(loaded, WatchDeal(paged, 4.0, 5.0), dict(SEED_RATES))
    assert message.kind == "watch_deal"
    assert message.dedupe_key == "watch-deal:7:20261201T0930"
    assert message.title == f"{loaded.item.name} 20% under estimate"
    assert message.url == "/listings/7/open"
    unpaged = Listing(id=8, url=None, observed_at=POSTED)
    assert deal_message(loaded, WatchDeal(unpaged, 4.0, 5.0), {}).url == f"/watch/{watch.id}"


async def _view(session, settings, at=NOW):
    [loaded] = await enabled_watches(session)
    state, _ = await current_state(session, at)
    view, valuation = await view_for(session, loaded, state, at, settings)
    return loaded, view, valuation.rates


async def test_send_watch_deals_sends_each_new_deal_once(
    session, settings, watch, item, make_listing
):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    loaded, view, rates = await _view(session, settings)
    assert await send_watch_deals(session, settings, loaded, view, rates) == 1
    assert await send_watch_deals(session, settings, loaded, view, rates) == 0


async def test_with_holdings_saved_only_a_deal_they_can_pay_is_sent(
    session, settings, watch, item, make_listing, market
):
    """The 4 Ist ask is the deal: 3 Ist cannot pay it, 4 can."""
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    await save_holdings(session, market, {"ist": 3})
    assert await evaluate_all(session, settings, NOW) == 0
    await save_holdings(session, market, {"ist": 4})
    assert await evaluate_all(session, settings, NOW + timedelta(minutes=5)) == 1


async def test_a_watch_with_the_box_unticked_notifies_whatever_is_held(
    session, settings, watch, item, make_listing, market
):
    """3 Ist cannot pay the 4 Ist ask, and the watch asked to hear of it anyway."""
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    await save_holdings(session, market, {"ist": 3})
    watch.only_affordable = False
    await session.flush()
    assert await evaluate_all(session, settings, NOW) == 1


async def test_send_watch_deals_leaves_out_what_the_holdings_cannot_pay(
    session, settings, watch, item, make_listing
):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    loaded, view, rates = await _view(session, settings)
    assert await send_watch_deals(session, settings, loaded, view, rates, {"ber": 1}) == 0
    # With nothing held, nothing is filtered, as on the Market page.
    assert await send_watch_deals(session, settings, loaded, view, rates, {}) == 1


async def test_send_watch_deals_switched_off_sends_nothing(
    session, settings, watch, item, make_listing
):
    await priced(session, item, make_listing)
    await asking(session, item, make_listing, 4)
    loaded, view, rates = await _view(session, settings)
    off = settings.model_copy(update={"watch_deals_enabled": False})
    assert await send_watch_deals(session, off, loaded, view, rates) == 0
