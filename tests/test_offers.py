"""Rune deals: which open offers are worth a notification, and what it says."""

from datetime import UTC, datetime

import pytest

from sqlalchemy import select

from d2_trader.currency import SEED_RATES
from d2_trader.markets import MarketKey
from d2_trader.models import Listing, Notification, Watchlist
from d2_trader.seasons import Phase, SeasonState
from d2_trader.services.offers import (
    RuneDeal,
    deals_paused,
    rune_deals,
    runes_from,
    send_rune_deals,
    watched_currencies,
)
from d2_trader.services.holdings import save_holdings
from d2_trader.services.pricing import store_listings
from d2_trader.services.rune_values import Ask, RuneAsks, rune_item
from d2_trader.services.watch import add_watch
from conftest import NOW

POSTED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
ESTIMATES = {"mal": 0.67, "ist": 1.0, "ber": 12.5, "jah": 17.0, "pul": 0.33}


def ask(value: float, listing_id: int = 1, url: str | None = "https://t/1", wanted=None) -> Ask:
    listing = Listing(id=listing_id, url=url, observed_at=POSTED)
    return Ask(listing, value, wanted)


def ranked(*asks: Ask) -> RuneAsks:
    return RuneAsks(list(asks), 0, POSTED)


def find(asks: dict[str, RuneAsks], floor: str = "mal", discount: float = 0.10):
    return rune_deals(asks, ESTIMATES, MarketKey(), floor, discount)


def test_mal_and_above_are_watched_from_a_mal_floor():
    watched = runes_from("Mal")
    assert {"mal", "ist", "ber", "zod"} <= watched
    assert not {"um", "pul", "el"} & watched


def test_a_floor_that_is_not_a_rune_is_refused():
    with pytest.raises(ValueError, match="not a rune"):
        runes_from("gold")


def test_an_offer_ten_percent_under_is_a_deal():
    [deal] = find({"ber": ranked(ask(11.25))})
    assert deal.rune == "ber"
    assert deal.discount == pytest.approx(0.10)


def test_an_offer_just_short_of_the_discount_is_not():
    assert find({"ber": ranked(ask(11.3))}) == []


def test_a_rune_under_the_floor_is_never_a_deal():
    assert find({"pul": ranked(ask(0.1))}) == []


def test_the_floor_and_discount_are_the_callers():
    assert find({"pul": ranked(ask(0.25))}, floor="pul", discount=0.2)


def test_a_rune_with_no_estimate_has_nothing_to_be_under():
    assert find({"zod": ranked(ask(1.0))}) == []


def test_the_biggest_discount_comes_first():
    deals = find({"ber": ranked(ask(11.0, 1)), "jah": ranked(ask(12.0, 2))})
    assert [d.rune for d in deals] == ["jah", "ber"]


def test_a_deal_reads_as_its_price_against_the_estimate():
    deal = RuneDeal("ber", ask(10.0, 7), 12.5, MarketKey())
    assert deal.title == "Ber 20% under estimate"
    assert deal.body.startswith("10.00 Ist each, estimate 12.50 Ist (PC")
    assert deal.url == "/listings/7/open"


def test_a_bid_paying_in_the_rune_says_so():
    deal = RuneDeal("ber", ask(10.0, wanted="jah"), 12.5, MarketKey())
    assert deal.body.endswith("Someone wanting Jah pays in it.")


def test_a_listing_with_no_page_has_no_link():
    assert RuneDeal("ber", ask(10.0, url=None), 12.5, MarketKey()).url is None


def test_one_offer_has_one_key_until_it_is_edited():
    first = RuneDeal("ber", ask(10.0, 7), 12.5, MarketKey())
    again = RuneDeal("ber", ask(9.0, 7), 12.0, MarketKey())
    assert first.key == again.key == "rune-deal:7:ber:20261201T0930"
    edited = Listing(id=7, url="x", observed_at=datetime(2026, 12, 1, 11, tzinfo=UTC))
    assert RuneDeal("ber", Ask(edited, 10.0), 12.5, MarketKey()).key != first.key


def test_ladder_deals_pause_between_seasons_and_non_ladder_ones_do_not():
    off = SeasonState(Phase.OFFSEASON)
    assert deals_paused(off, ladder=True)
    assert not deals_paused(off, ladder=False)
    assert not deals_paused(SeasonState(Phase.MID), ladder=True)


# --- sending -------------------------------------------------------------------------

MID = SeasonState(Phase.MID)


async def store_ber_asks(session, make_listing):
    """Ber asked at its 12.5 Ist seed three times, and once 12% under it."""
    ber = await rune_item(session, "ber")
    prices = (12.5, 12.5, 12.5, 11.0)
    asks = [make_listing(f"a{n}", p, kind="ask", quantity=1) for n, p in enumerate(prices)]
    await store_listings(session, ber.id, asks, NOW)


async def watch_rune(session, rune="ber", mode="softcore", name="Runes", only_affordable=True):
    watchlist = Watchlist(name=name)
    session.add(watchlist)
    item = await rune_item(session, rune)
    watch = await add_watch(session, watchlist.id, item.id, MarketKey(mode=mode), None)
    watch.only_affordable = only_affordable
    await session.flush()


async def test_a_rune_on_no_watchlist_sends_nothing(session, settings, make_listing):
    """Neither does one watched in another market, nor another rune being watched."""
    await store_ber_asks(session, make_listing)
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 0
    await watch_rune(session, mode="hardcore")
    await watch_rune(session, rune="jah", name="Others")
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 0


async def test_watched_currencies_lets_the_watch_asking_for_everything_win(session):
    assert await watched_currencies(session, MarketKey()) == {}
    await watch_rune(session)
    assert await watched_currencies(session, MarketKey()) == {"ber": True}
    await watch_rune(session, name="Every Ber", only_affordable=False)
    assert await watched_currencies(session, MarketKey()) == {"ber": False}


async def test_a_watch_with_the_box_unticked_sends_what_the_holdings_cannot_pay(
    session, settings, make_listing
):
    await store_ber_asks(session, make_listing)
    await watch_rune(session, only_affordable=False)
    await save_holdings(session, MarketKey(), {"ist": 10})
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 1


async def test_a_deal_against_a_seed_is_sent_once(session, settings, make_listing):
    """A rune the model has not fitted yet is still valued, as the Market page values it."""
    await store_ber_asks(session, make_listing)
    await watch_rune(session)
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 1
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 0
    [row] = (await session.execute(select(Notification))).scalars()
    assert row.title == "Ber 12% under estimate"


async def test_a_deal_is_measured_against_the_rates_it_is_given(session, settings, make_listing):
    """A pinned rate wins over the model on the page, so it does in the alert too."""
    await store_ber_asks(session, make_listing)
    await watch_rune(session)
    pinned = {**SEED_RATES, "ber": 11.5}
    assert await send_rune_deals(session, settings, MarketKey(), pinned, MID, NOW) == 0


async def test_no_deal_is_sent_when_switched_off_or_paused(session, settings, make_listing):
    await store_ber_asks(session, make_listing)
    await watch_rune(session)
    off = settings.model_copy(update={"rune_deals_enabled": False})
    assert await send_rune_deals(session, off, MarketKey(), SEED_RATES, MID, NOW) == 0
    between = SeasonState(Phase.OFFSEASON)
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, between, NOW) == 0


async def test_with_holdings_saved_only_a_deal_they_can_pay_is_sent(
    session, settings, make_listing
):
    """The 11 Ist Ber is the deal: 10 Ist cannot pay it, 11 can."""
    await store_ber_asks(session, make_listing)
    await watch_rune(session)
    await save_holdings(session, MarketKey(), {"ist": 10})
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 0
    await save_holdings(session, MarketKey(), {"ist": 11})
    assert await send_rune_deals(session, settings, MarketKey(), SEED_RATES, MID, NOW) == 1
