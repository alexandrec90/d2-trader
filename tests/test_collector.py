from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from test_diablo2io import BANNER
from test_traderie import raw_listing

from d2_trader.currency import GOODS, SEED_RATES
from d2_trader.markets import MarketKey
from d2_trader.sources.traderie import RUNE_ITEM_IDS
from d2_trader.models import Item, Listing, Notification, Watchlist
from d2_trader.services import collector
from d2_trader.services.calendar import ensure_seed_seasons, load_seasons
from d2_trader.services.catalog import get_or_create_market
from d2_trader.services.collector import (
    LISTING_KINDS,
    SourceDisabled,
    Target,
    measured_targets,
    shuffled,
    watched_targets,
)
from d2_trader.services.pricing import store_listings
from d2_trader.sources.types import ParsedListing
from d2_trader.services.goods_values import fit_market_goods
from d2_trader.services.rates import load_rates, rate_rows
from d2_trader.services.rune_values import fit_market, rune_item
from d2_trader.services.snapshots import goods_fit_to_json, load_snapshot
from d2_trader.services.watch import add_watch, enabled_watches
from d2_trader.services.zone_watch import save_watched_zones
from d2_trader.sources.diablo2io import CATEGORIES
from d2_trader.sources.http import SourceBlocked

NOW = datetime(2026, 11, 6, tzinfo=UTC)
NEWS_PATH = "/en-us/api/feed/diablo-2-resurrected"
ARTICLE_PATH = "/en-us/article/24316567/diablo-ii-resurrected-ladder-season-16"
NEWS = {"contentItems": [{"properties": {"newsPath": ARTICLE_PATH}}]}
ARTICLE = """
<p>Ladder Season 15 Ends: Monday, November 9, 11 a.m. PST</p>
<p>Ladder Season 16 Starts: Friday, November 13, 5 p.m. PST</p>
"""


def transport(pages, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        status, body = pages.get(request.url.path, (404, ""))
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handler)


@pytest_asyncio.fixture
async def watch(session, item, market):
    session.add(Watchlist(name="L"))
    await session.flush()
    watchlist = (await session.execute(select(Watchlist))).scalars().first()
    return await add_watch(session, watchlist.id, item.id, market, None)


async def count(session, model=Listing):
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_one_item_on_two_lists_is_collected_once(session, watch, item, market):
    other = Watchlist(name="M")
    session.add(other)
    await session.flush()
    await add_watch(session, other.id, item.id, market, None)
    watches = await enabled_watches(session)
    assert watched_targets(watches) == [Target(watch.item, market)]


async def test_one_item_on_two_markets_is_two_targets(session, watch, item):
    await add_watch(session, watch.watchlist_id, item.id, MarketKey(ladder=False), None)
    assert len(watched_targets(await enabled_watches(session))) == 2


async def test_catalog_sync_fills_items(session, settings):
    index = '<h3 class="z-sort-name"><a href="/misc/ber-t1.html">Ber</a></h3>'
    pages = {f"/{c}/": (200, "") for c in CATEGORIES} | {"/misc/": (200, index)}
    assert await collector.sync_catalog(session, settings, NOW, transport(pages)) == 1
    assert await count(session, Item) == 1


async def test_a_switched_off_source_makes_no_requests(session, settings, watch):
    settings.diablo2io_enabled = False
    seen = []
    with pytest.raises(SourceDisabled):
        await collector.sync_catalog(session, settings, NOW, transport({}, seen))
    assert seen == []


async def test_traderie_makes_no_requests_unless_enabled(session, settings, watch):
    """The promise the Traderie decision rests on, and it must never quietly regress."""
    seen = []
    with pytest.raises(SourceDisabled, match="TRADERIE_ENABLED"):
        await collector.collect_traderie(session, settings, NOW, transport({}, seen))
    with pytest.raises(SourceDisabled):
        await collector.refresh_rates(session, settings, NOW, transport({}, seen))
    assert seen == []


def traderie_api(listing=None):
    return {
        "/api/diablo2resurrected/items": (200, {"items": [{"id": "77", "name": "Test Crest"}]}),
        "/api/diablo2resurrected/listings": (200, {"listings": [listing or raw_listing()]}),
    }


async def test_enabled_traderie_collects_every_kind(session, settings, watch, item):
    settings.traderie_enabled = True
    seen = []
    await collector.collect_traderie(session, settings, NOW, transport(traderie_api(), seen))
    assert item.traderie_id == "77"
    assert await count(session) == 3  # The same fake listing as an ask, a bid and a sale.
    calls = [r for r in seen if r.url.path.endswith("/listings")]
    query = parse_qs(calls[0].url.query.decode())
    assert query["prop_Mode"] == ["softcore"]
    assert query["prop_Ladder"] == ["true"]


async def test_a_resolved_traderie_id_is_not_searched_again(session, settings, watch, item):
    settings.traderie_enabled = True
    item.traderie_id = "77"
    seen = []
    await collector.collect_traderie(session, settings, NOW, transport(traderie_api(), seen))
    assert not [r for r in seen if r.url.path.endswith("/items")]


async def test_an_item_traderie_does_not_list_is_skipped(session, settings, watch):
    settings.traderie_enabled = True
    pages = {"/api/diablo2resurrected/items": (200, {"items": []})}
    assert await collector.collect_traderie(session, settings, NOW, transport(pages)) == 0


async def test_a_blocked_traderie_stops_the_run(session, settings, watch):
    settings.traderie_enabled = True
    pages = {"/api/diablo2resurrected/items": (402, "")}
    with pytest.raises(SourceBlocked):
        await collector.collect_traderie(session, settings, NOW, transport(pages))


def rune_sales(sold: dict[str, list[dict]]):
    """Traderie answering each rune's completed sales with `sold[rune]`, or nothing."""
    return rune_listings(sold, {})


def rune_listings(sold: dict[str, list[dict]], asks: dict[str, list[dict]], seen=None, bids=None):
    """Traderie answering each rune's sales and open asks, and recording what was asked."""
    by_kind = {
        kind: {RUNE_ITEM_IDS[rune]: rows for rune, rows in found.items()}
        for kind, found in (("sold", sold), ("ask", asks), ("bid", bids or {}))
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        query = parse_qs(request.url.query.decode())
        kind = "sold" if query.get("completed") == ["true"] else "ask"
        kind = "bid" if query.get("selling") == ["false"] else kind
        if seen is not None:
            seen.append((query["item"][0], kind))
        return httpx.Response(200, json={"listings": by_kind[kind].get(query["item"][0], [])})

    return httpx.MockTransport(handler)


def sold_for_ist(n: int, ist: float) -> dict:
    return raw_listing(id=f"s{n}", prices=[{"name": "Ist Rune", "quantity": ist, "group": 0}])


async def test_rates_are_measured_per_watched_market(session, settings, watch):
    settings.traderie_enabled = True
    sales = rune_sales({"jah": [sold_for_ist(n, 40) for n in range(6)]})
    await collector.refresh_rates(session, settings, NOW, sales)
    assert (await load_rates(session, watch.market_id))["jah"] == pytest.approx(40, rel=0.05)
    assert await rate_rows(session)


async def test_the_rates_job_keeps_its_fits_for_the_market_page(session, settings, watch):
    settings.traderie_enabled = True
    sales = rune_sales({"jah": [sold_for_ist(n, 40) for n in range(6)]})
    await collector.refresh_rates(session, settings, NOW, sales)
    seasons = await load_seasons(session)
    runes, goods = await load_snapshot(session, MarketKey(), seasons, NOW)
    assert runes == await fit_market(session, MarketKey(), seasons, NOW)
    assert runes.today()["jah"] == pytest.approx(40, rel=0.05)
    live = await fit_market_goods(session, MarketKey(), runes, seasons, NOW)
    assert goods_fit_to_json(goods) == goods_fit_to_json(live)  # A path comes back a list.


async def test_rune_sales_are_kept_under_the_rune(session, settings, watch):
    """Kept, so the next fit still has them after Traderie's page has moved on."""
    settings.traderie_enabled = True
    sales = rune_sales({"jah": [sold_for_ist(n, 40) for n in range(6)]})
    await collector.refresh_rates(session, settings, NOW, sales)
    jah = (await session.execute(select(Item).where(Item.name == "Jah"))).scalar_one()
    assert jah.traderie_id == RUNE_ITEM_IDS["jah"]
    assert await count(session) == 6
    await collector.refresh_rates(session, settings, NOW, rune_sales({}))
    assert (await load_rates(session, watch.market_id))["jah"] == pytest.approx(40, rel=0.05)


async def test_each_runes_sales_asks_and_bids_are_fetched_once(session, settings):
    settings.traderie_enabled = True
    seen = []
    await collector.refresh_rates(session, settings, NOW, rune_listings({}, {}, seen))
    assert sorted(seen) == sorted((i, k) for i in RUNE_ITEM_IDS.values() for k in LISTING_KINDS)


async def test_collect_rune_listings_stores_one_markets_listings(session, settings):
    found = rune_listings(
        {"jah": [sold_for_ist(n, 40) for n in range(3)]},
        {"ber": [sold_for_ist(n + 10, 20) for n in range(2)]},
        bids={"ber": [sold_for_ist(20, 12)]},
    )
    async with collector._client(settings, 0, found) as client:
        stored = await collector.collect_rune_listings(session, client, MarketKey(), NOW)
    assert stored == 6
    kinds = sorted((await session.execute(select(Listing.kind))).scalars().all())
    assert kinds == ["ask", "ask", "bid", "sold", "sold", "sold"]


async def test_rune_asks_are_kept_but_never_value_a_rune(session, settings):
    """An ask is not a trade: ten silly asks leave Jah at its seed."""
    settings.traderie_enabled = True
    asks = rune_listings({}, {"jah": [sold_for_ist(n, 400) for n in range(10)]})
    await collector.refresh_rates(session, settings, NOW, asks)
    kinds = (await session.execute(select(Listing.kind))).scalars().all()
    assert kinds == ["ask"] * 10
    default = await get_or_create_market(session, MarketKey())
    assert (await load_rates(session, default.id))["jah"] == SEED_RATES["jah"]


def ber_asks() -> dict[str, list[dict]]:
    """Ber at its 12.5 Ist seed three times, then 12% and 4% under it; Pul far under."""
    asks = [sold_for_ist(n, ist) for n, ist in enumerate((12.5, 12.5, 12.5, 11.0, 12.0))]
    return {"ber": asks, "pul": [sold_for_ist(9, 0.1)]}


async def watch_ber(session):
    watchlist = Watchlist(name="Runes")
    session.add(watchlist)
    ber = await rune_item(session, "ber")
    await add_watch(session, watchlist.id, ber.id, MarketKey(), None)


async def test_the_rates_job_sends_each_high_rune_deal_once(session, settings):
    settings.traderie_enabled = True
    await watch_ber(session)
    await collector.refresh_rates(session, settings, NOW, rune_listings({}, ber_asks()))
    await collector.refresh_rates(session, settings, NOW, rune_listings({}, ber_asks()))
    [row] = (await session.execute(select(Notification))).scalars()
    assert row.kind == "rune_deal"
    assert row.title == "Ber 12% under estimate"
    assert row.url.startswith("/listings/") and row.url.endswith("/open")


async def test_the_rates_job_is_quiet_about_a_rune_nobody_watches(session, settings):
    settings.traderie_enabled = True
    await collector.refresh_rates(session, settings, NOW, rune_listings({}, ber_asks()))
    assert await count(session, Notification) == 0


async def test_rune_deals_can_be_switched_off(session, settings):
    await watch_ber(session)
    off = settings.model_copy(update={"traderie_enabled": True, "rune_deals_enabled": False})
    await collector.refresh_rates(session, off, NOW, rune_listings({}, ber_asks()))
    assert await count(session, Notification) == 0


async def test_a_rune_with_too_few_trades_keeps_its_seed(session, settings, watch):
    settings.traderie_enabled = True
    sales = rune_sales({"jah": [sold_for_ist(n, 40) for n in range(4)]})
    await collector.refresh_rates(session, settings, NOW, sales)
    assert (await load_rates(session, watch.market_id))["jah"] == SEED_RATES["jah"]


async def test_rates_are_also_measured_where_fg_prices_need_them(session, settings):
    """No watch, but rune prices in fg: the fg rate needs that market's rune values."""
    settings.traderie_enabled = True
    ber = Item(name="Ber", category="misc")
    session.add(ber)
    await session.flush()
    hardcore = MarketKey(mode="hardcore")
    listing = ParsedListing("d2jsp", "1", "ask", hardcore, [[("fg", 150.0)]], NOW, quantity=1)
    await store_listings(session, ber.id, [listing], NOW)
    seen = []
    pages = {"/api/diablo2resurrected/listings": (200, {"listings": []})}
    await collector.refresh_rates(session, settings, NOW, transport(pages, seen))
    calls = [parse_qs(r.url.query.decode()) for r in seen if r.url.path.endswith("/listings")]
    assert {c["prop_Mode"][0] for c in calls} == {"hardcore", "softcore"}


async def test_the_default_market_is_measured_before_anything_is_watched(session, settings):
    settings.traderie_enabled = True
    sales = rune_sales({"jah": [sold_for_ist(n, 40) for n in range(6)]})
    await collector.refresh_rates(session, settings, NOW, sales)
    default = await get_or_create_market(session, MarketKey())
    assert (await load_rates(session, default.id))["jah"] == pytest.approx(40, rel=0.05)


def goods_api(seen, known=("Key of Hate",)):
    """Traderie listing only `known` goods, each with one listing of every kind."""

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        query = parse_qs(request.url.query.decode())
        seen.append((request.url.path.rsplit("/", 1)[-1], query))
        if request.url.path.endswith("/items"):
            name = query["search"][0]
            found = [{"id": f"id-{name}", "name": name}] if name in known else []
            return httpx.Response(200, json={"items": found})
        return httpx.Response(200, json={"listings": [raw_listing()]})

    return httpx.MockTransport(handler)


async def test_goods_are_collected_for_the_default_market(session, settings):
    settings.traderie_enabled = True
    seen = []
    assert await collector.collect_goods(session, settings, NOW, goods_api(seen)) == 3
    kinds = set((await session.execute(select(Listing.kind))).scalars())
    assert kinds == set(LISTING_KINDS)
    item = (await session.execute(select(Item).where(Item.name == "Key of Hate"))).scalar_one()
    assert item.traderie_id == "id-Key of Hate"
    searches = [q["search"][0] for path, q in seen if path == "items"]
    assert sorted(searches) == sorted(GOODS.values())  # Each looked up once, found or not.


async def test_collect_goods_listings_counts_what_it_stored(session, settings):
    async with collector._client(settings, 0, goods_api([])) as client:
        assert await collector.collect_goods_listings(session, client, MarketKey(), NOW) == 3


async def test_goods_make_no_requests_unless_traderie_is_enabled(session, settings):
    seen = []
    with pytest.raises(SourceDisabled, match="README"):
        await collector.collect_goods(session, settings, NOW, goods_api(seen))
    assert seen == []


async def test_measured_targets_are_the_default_and_the_watched(session, watch, item):
    hardcore = MarketKey(mode="hardcore")
    await add_watch(session, watch.watchlist_id, item.id, hardcore, None)
    markets = await measured_targets(session, NOW)
    assert set(markets.values()) == {MarketKey(), hardcore}


async def test_the_rates_job_stores_goods_values_too(session, settings):
    settings.traderie_enabled = True
    shards = [{"name": "Deep Worldstone Shard", "quantity": 20, "group": 0}]
    sales = rune_sales(
        {
            "jah": [sold_for_ist(n, 20) for n in range(6)],
            "ist": [raw_listing(id=f"g{n}", prices=shards) for n in range(6)],
        }
    )
    await collector.refresh_rates(session, settings, NOW, sales)
    default = await get_or_create_market(session, MarketKey())
    rates = await load_rates(session, default.id)
    assert rates["deep worldstone shard"] == pytest.approx(0.05, rel=0.05)


def test_a_shuffled_list_has_the_same_things_in_it():
    things = list(range(20))
    assert sorted(shuffled(things)) == things
    assert things == list(range(20))  # Untouched.


async def test_season_sync_records_official_dates_and_says_so(session, settings):
    await ensure_seed_seasons(session)
    pages = {
        NEWS_PATH: (200, NEWS),
        ARTICLE_PATH: (200, ARTICLE),
        "/": (200, BANNER),
    }
    assert await collector.sync_seasons(session, settings, NOW, transport(pages)) == 2
    seasons = {s.number: s for s in await load_seasons(session)}
    assert seasons[15].end_source == "blizzard"
    assert seasons[16].start_source == "blizzard"
    assert seasons[16].url.endswith("ladder-season-16")
    titles = set((await session.execute(select(Notification.title))).scalars())
    assert "Season 15 end date set" in titles
    assert "Season 16 start date set" in titles


async def test_season_sync_fails_loudly_when_blizzards_format_moves(session, settings):
    await ensure_seed_seasons(session)
    pages = {NEWS_PATH: (200, "<html>redesigned</html>"), "/": (200, BANNER)}
    with pytest.raises(ValueError, match="no schedule"):
        await collector.sync_seasons(session, settings, NOW, transport(pages))


async def test_a_failed_cross_check_does_not_cost_the_official_dates(session, settings):
    await ensure_seed_seasons(session)
    pages = {NEWS_PATH: (200, NEWS), ARTICLE_PATH: (200, ARTICLE), "/": (403, "")}
    assert await collector.sync_seasons(session, settings, NOW, transport(pages)) == 2


async def test_conflicting_sources_raise_a_notification(session, settings):
    await ensure_seed_seasons(session)
    wrong = BANNER.replace("14th November", "21st November")
    pages = {NEWS_PATH: (200, NEWS), ARTICLE_PATH: (200, ARTICLE), "/": (200, wrong)}
    await collector.sync_seasons(session, settings, NOW, transport(pages))
    titles = set((await session.execute(select(Notification.title))).scalars())
    assert "Season 16 dates disagree" in titles
    seasons = {s.number: s for s in await load_seasons(session)}
    assert seasons[16].starts_at == datetime(2026, 11, 14, 1, tzinfo=UTC)


async def test_a_season_milestone_is_sent_once(session, settings):
    await ensure_seed_seasons(session)
    soon = datetime(2026, 11, 8, tzinfo=UTC)
    assert await collector.send_season_events(session, soon) == 1
    assert await collector.send_season_events(session, soon) == 0


TZ_PATH = "/api/trackers/terror-zone"
TZ_MID_SLOT = datetime(2026, 11, 30, 19, 51, tzinfo=UTC)


def tracker(current, upcoming, seen=None):
    return transport({TZ_PATH: (200, {"current": current, "next": upcoming})}, seen)


async def test_a_watched_next_terror_zone_is_sent_once(session, settings):
    reply = tracker("Blood Moor and Den of Evil", "Chaos Sanctuary")
    assert await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply) == 1
    assert await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply) == 0
    [row] = (await session.execute(select(Notification))).scalars()
    assert row.kind == "terror_zone"
    assert row.title == "Terror zone next: Chaos Sanctuary"
    assert row.url == "https://d2runewizard.com/terror-zone-tracker"


async def test_the_zone_announced_as_next_is_not_announced_again_once_up(session, settings):
    coming = tracker("Jail", "Travincal")
    await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, coming)
    up = tracker("Travincal", "Jail")
    later = datetime(2026, 11, 30, 20, 10, tzinfo=UTC)
    assert await collector.watch_terror_zones(session, settings, later, up) == 0


async def test_unwatched_terror_zones_send_nothing(session, settings):
    reply = tracker("Blood Moor and Den of Evil", "Arcane Sanctuary")
    assert await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply) == 0


async def test_the_terror_zones_watched_are_the_ones_picked_on_the_page(session, settings):
    await save_watched_zones(session, {"cow-level"})
    reply = tracker("Travincal", "Moo Moo Farm")
    assert await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply) == 1
    [row] = (await session.execute(select(Notification))).scalars()
    assert row.title == "Terror zone next: Moo Moo Farm"
    assert row.body == "Moo Moo Farm, from 3:00 PM to 3:30 PM EST."


async def test_with_no_zone_picked_no_terror_zone_is_sent(session, settings):
    await save_watched_zones(session, set())
    reply = tracker("Travincal", "Chaos Sanctuary")
    assert await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply) == 0


async def test_switched_off_terror_zones_make_no_requests(session, settings):
    seen = []
    off = settings.model_copy(update={"terror_zones_enabled": False})
    with pytest.raises(SourceDisabled, match="TERROR_ZONES_ENABLED"):
        await collector.watch_terror_zones(session, off, TZ_MID_SLOT, tracker("x", "y", seen))
    assert seen == []


async def test_a_changed_tracker_reply_fails_the_run(session, settings):
    reply = transport({TZ_PATH: (200, {"zones": []})})
    with pytest.raises(ValueError, match="no terror zone"):
        await collector.watch_terror_zones(session, settings, TZ_MID_SLOT, reply)
