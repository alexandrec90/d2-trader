"""The Market page: every rune's and currency's value, one at a time in depth, the
discounts on Mal and above that the saved holdings can pay for, a deal checker and the
rates everything is valued at.

It replaced four tabs (Runes, Trade up, Currencies, Rates); their old addresses redirect
here, keeping their query, so a bookmark still lands on the same market.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.config import Settings
from d2_trader.currency import GOODS, GOODS_BY_FAMILY, MIN_RATE_SAMPLES, RUNES, display_name
from d2_trader.deals import Deal, Estimate, UnreadableDeal, judge, parse_side
from d2_trader.goods import GoodsFit
from d2_trader.markets import GAME_VERSIONS, MODES, PLATFORMS, MarketKey
from d2_trader.models import Listing, utcnow
from d2_trader.rune_model import RuneFit
from d2_trader.seasons import Season
from d2_trader.services.calendar import current_state
from d2_trader.services.goods_values import fit_market_goods
from d2_trader.services.holdings import load_holdings
from d2_trader.services.rates import load_rates, manual_currencies
from d2_trader.services.rune_values import (
    HIGH_FROM,
    active_asks,
    discounts,
    fit_market,
    measured_markets,
    rank_asks,
)
from d2_trader.services.visits import visited_urls
from d2_trader.sources.traderie import RUNE_ITEM_IDS
from d2_trader.trend import PathPoint
from d2_trader.web.charts import Chart, rune_chart
from d2_trader.web.pages import get_session, render
from d2_trader.web.routes_admin import rates_context

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]
# The runes Traderie is asked about, most valuable first: the rest only ever appear as
# payment, too rarely to value.
CHARTED = sorted(RUNE_ITEM_IDS, key=RUNES.index, reverse=True)
PAGE = "/market"
# The tabs this page replaced, each sent here with its query.
REPLACED = ("/runes", "/trade-up", "/currencies", "/rates")


def hours_label(hours: int) -> str:
    """A poll interval as the page says it: "every hour", "every 12 hours"."""
    return "hour" if hours == 1 else f"{hours} hours"


def market_query(market: MarketKey) -> str:
    ladder = "true" if market.ladder else "false"
    return (
        f"platform={market.platform}&mode={market.mode}&ladder={ladder}"
        f"&version={market.game_version}"
    )


def page_market(
    platform: Annotated[str, Query()] = "PC",
    mode: Annotated[str, Query()] = "softcore",
    ladder: Annotated[bool, Query()] = True,
    version: Annotated[str, Query()] = "rotw",
) -> MarketKey:
    """The market a page's query asks for, each bad part replaced by the default."""
    return MarketKey(
        platform if platform in PLATFORMS else "PC",
        mode if mode in MODES else "softcore",
        ladder,
        version if version in GAME_VERSIONS else "rotw",
    )


# A page's market, read from its query by `page_market`.
PageMarket = Annotated[MarketKey, Depends(page_market)]


@dataclass(frozen=True)
class PageAsk:
    """The rest of the Market page's query: what is open, and what is being checked."""

    item: str = ""  # The rune or currency shown in depth.
    show_all: bool = False  # Every discount, not only what the holdings can pay for.
    give: str = ""
    get: str = ""


def page_ask(
    item: Annotated[str, Query(max_length=60)] = "",
    show_all: Annotated[bool, Query(alias="all")] = False,
    give: Annotated[str, Query(max_length=200)] = "",
    get: Annotated[str, Query(max_length=200)] = "",
) -> PageAsk:
    return PageAsk(item.strip().lower(), show_all, give, get)


async def open_offers(
    session: AsyncSession, market: MarketKey, settings: Settings, now: datetime
) -> list[tuple[str, Listing]]:
    """Every rune and good on offer, as of each one's own job: its latest run still saw it,
    and it was posted or edited inside `listing_max_age_hours`."""
    runes_since = now - timedelta(hours=settings.rates_poll_hours + 1)
    goods_since = now - timedelta(hours=settings.goods_poll_hours + 1)
    posted_since = now - timedelta(hours=settings.listing_max_age_hours)
    runes = await active_asks(session, market, runes_since, posted_since=posted_since)
    goods = await active_asks(session, market, goods_since, list(GOODS), posted_since)
    return not_mine(runes + goods, settings.traderie_username)


def not_mine(rows: list[tuple[str, Listing]], username: str) -> list[tuple[str, Listing]]:
    """Leave out the operator's own offers: one cannot take a trade one posted.

    Traderie usernames are matched without regard to case. A listing stored before its
    poster was read has none, so it stays until the next collection names one.
    """
    own = username.strip().casefold()
    if not own:
        return rows
    return [
        (name, listing)
        for name, listing in rows
        if str((listing.attrs or {}).get("poster") or "").casefold() != own
    ]


async def valuation_rates(
    session: AsyncSession, fit: RuneFit, goods: GoodsFit | None = None
) -> dict[str, float]:
    """Today's modelled values, over the runes' seeds; a rate pinned by hand still wins.

    A good's seed is a guess and would rank a guess as a bargain, so one not measured
    here has no value at all.
    """
    base = await load_rates(session, None)
    pinned = {c: base[c] for c in await manual_currencies(session) if c in base}
    seeds = {c: v for c, v in base.items() if c not in GOODS}
    measured = goods.measured() if goods else {}
    return {**seeds, **fit.today(), **measured, **pinned}


@dataclass(frozen=True)
class Series:
    """One rune's or currency's modelled value, day by day, and the trades behind it."""

    key: str
    name: str
    kind: str  # "rune" or "good".
    path: list[PathPoint]
    observed: list[tuple[date, float]]
    direct: int  # Trades naming it.

    @property
    def today(self) -> PathPoint:
        return self.path[-1]

    @property
    def few(self) -> bool:
        """Too few trades to value anything else by; a rune is valued through the rest."""
        return self.kind == "good" and self.direct < MIN_RATE_SAMPLES


def series(key: str, fit: RuneFit, goods: GoodsFit) -> Series | None:
    """A charted rune's or a traded good's series; None for anything without one.

    A rune needs Ber valued too, since the page also says what it is in Ber.
    """
    if key in CHARTED:
        path = fit.paths.get(key)
        if not path or not fit.today().get("ber"):
            return None
        return Series(key, key.title(), "rune", path, fit.observed.get(key, []), fit.direct.get(key, 0))
    path = goods.paths.get(key)
    if key not in GOODS or not path:
        return None
    return Series(key, GOODS[key], "good", path, goods.observed.get(key, []), goods.direct.get(key, 0))


@dataclass(frozen=True)
class ValueGroup:
    title: str
    rows: list[Series]
    untraded: list[str]  # Named, so an empty family says why it is empty.


def value_groups(fit: RuneFit, goods: GoodsFit) -> list[ValueGroup]:
    """The runes, most valuable first, then each family of goods."""
    runes = [s for s in (series(r, fit, goods) for r in CHARTED) if s]
    groups = [ValueGroup("Runes", runes, [])]
    for family, names in GOODS_BY_FAMILY.items():
        found = [(name, series(name.lower(), fit, goods)) for name in names]
        rows = [s for _, s in found if s]
        groups.append(ValueGroup(family, rows, [name for name, s in found if s is None]))
    return groups


def series_chart(
    chosen: Series, fit: RuneFit, seasons: list[Season], now: datetime
) -> Chart | None:
    """The chosen series over time; a rune's tooltip says its value in Ber too."""
    ber = fit.today().get("ber") if chosen.kind == "rune" else None
    title = f"{chosen.name} in Ist"
    return rune_chart(chosen.path, chosen.observed, seasons, ber=ber, now=now, title=title)


def estimates(fit: RuneFit, goods: GoodsFit, rates: Mapping[str, float]) -> dict[str, Estimate]:
    """What a deal may be valued by: traded runes, measured goods, and rates set by hand.

    `rates` is the final word on a value, since it holds the pins; an estimate it moves
    has no interval left.
    """
    points = {r: path[-1] for r, path in fit.paths.items() if path}
    points |= {g: goods.paths[g][-1] for g in goods.measured()}
    found = {}
    for currency in (*RUNES, *GOODS):
        value, point = rates.get(currency), points.get(currency)
        if value is None or (point is None and currency in RUNES):
            continue
        if point is not None and point.value == value:
            found[currency] = Estimate(point.value, point.low, point.high)
        else:
            found[currency] = Estimate(value, value, value)
    return found


def check_deal(
    give: str, get: str, values: Mapping[str, Estimate]
) -> tuple[Deal | None, str | None]:
    """The verdict on what was typed, or what is wrong with it."""
    if not give.strip() and not get.strip():
        return None, None
    try:
        return judge(parse_side(give), parse_side(get), values), None
    except UnreadableDeal as error:
        return None, str(error)


async def offers_context(
    session: AsyncSession, market: MarketKey, settings: Settings, ask: PageAsk, now: datetime
) -> dict[str, object]:
    """Values, the chosen item's chart and offers, the affordable discounts, the deal."""
    _, seasons = await current_state(session, now)
    fit = await fit_market(session, market, seasons, now)
    goods = await fit_market_goods(session, market, fit, seasons, now)
    rates = await valuation_rates(session, fit, goods)
    rows = await open_offers(session, market, settings, now)
    asks = rank_asks(rows, rates)
    held = await load_holdings(session, market)
    found = discounts(rows, rates, held if held and not ask.show_all else None)
    chosen = series(ask.item, fit, goods) if ask.item else None
    chart = series_chart(chosen, fit, seasons, now) if chosen else None
    cheapest = asks[chosen.key].cheapest if chosen and chosen.key in asks else []
    deal, deal_error = check_deal(ask.give, ask.get, estimates(fit, goods, rates))
    shown = [d.listing.url for d in found] + [a.listing.url for a in cheapest]
    return {
        "groups": value_groups(fit, goods),
        "ber": fit.today().get("ber"),
        "asks": asks,
        "chosen": chosen,
        "chart": chart,
        "held": held,
        "discounts": found,
        "trades": fit.trades,
        "goods_trades": sum(goods.direct.values()),
        "deal": deal,
        "deal_error": deal_error,
        "visited": await visited_urls(session, shown),
    }


@router.get(PAGE, response_class=HTMLResponse)
async def market_page(
    request: Request,
    session: Db,
    market: PageMarket,
    ask: Annotated[PageAsk, Depends(page_ask)],
):
    now = utcnow()
    settings = request.app.state.settings
    return await render(
        request,
        session,
        "market.html",
        market=market,
        query=market_query(market),
        markets=[(m, market_query(m)) for m in await measured_markets(session)],
        ask=ask,
        high_from=HIGH_FROM.title(),
        every=hours_label(settings.rates_poll_hours),
        goods_every=hours_label(settings.goods_poll_hours),
        names=[display_name(c) for c in (*GOODS, *reversed(RUNES))],
        **await offers_context(session, market, settings, ask, now),
        **await rates_context(session, now),
    )


def moved(request: Request) -> RedirectResponse:
    """A replaced tab's address, sent to the Market page with its query kept."""
    query = request.url.query
    return RedirectResponse(f"{PAGE}?{query}" if query else PAGE, status_code=308)


for _old in REPLACED:
    router.add_api_route(_old, moved, methods=["GET"], include_in_schema=False)
