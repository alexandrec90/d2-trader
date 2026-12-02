"""Watch deals: an open ask on a watched item well under its estimated price notifies."""

from datetime import UTC, datetime, timedelta

import pytest_asyncio
from sqlalchemy import select

from conftest import NOW
from d2_trader.models import Listing, Notification, Watchlist
from d2_trader.services.calendar import ensure_seed_seasons
from d2_trader.services.pricing import store_listings
from d2_trader.services.watch import WatchDeal, add_watch, evaluate_all, watch_deals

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


async def test_an_ask_with_no_page_links_to_the_watch(
    session, settings, watch, item, make_listing
):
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
