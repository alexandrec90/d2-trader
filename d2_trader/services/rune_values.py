"""Rune values per market, from the rune trades stored in `listings`.

Rune sales are kept like any other listing, so the model sees every trade since the
season began rather than only the latest page Traderie returns, and correcting the model
re-reads all of them.

This reads `listings` directly rather than through `market_view`, because it needs every
rune at once and not one item's summary. It keeps the same boundary: a ladder market reads
nothing from before its season began, and a non-ladder one nothing from before the last
transfer (or `HISTORY_DAYS`, if none is known). Asks and bids are read only while a collector
still sees them up, so none from an earlier season can appear either.
"""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.currency import (
    GOODS,
    RUNES,
    SEED_RATES,
    Alternative,
    alternative_value,
    normalize_currency,
    unit_value,
)
from d2_trader.markets import MarketKey
from d2_trader.models import CurrencyRate, Item, Listing, Market
from d2_trader.rune_model import RuneFit, Trade, fit_runes, trade_from
from d2_trader.seasons import Season, reset_days, season_floor, season_state
from d2_trader.services.catalog import comparable_market_ids, get_item_by_name, market_key
from d2_trader.services.fg_rates import rune_item_names
from d2_trader.services.holdings import can_pay_any
from d2_trader.sources import traderie
from d2_trader.stats import drop_outliers

HISTORY_DAYS = 120
CHEAPEST = 10
TRADED = frozenset((*RUNES, *GOODS))


async def rune_item(session: AsyncSession, rune: str, traderie_id: str | None = None) -> Item:
    """The catalog's row for a rune, under either name, made if the catalog lacks it.

    A new one is named as diablo2.io names it ("Lo"), so a later catalog sync updates
    that row instead of adding a second.
    """
    item = await get_item_by_name(session, rune) or await get_item_by_name(session, f"{rune} rune")
    if item is None:
        item = Item(name=rune.title(), category="misc")
        session.add(item)
    if traderie_id and not item.traderie_id:
        item.traderie_id = traderie_id
    await session.flush()
    return item


def model_floor(seasons: list[Season], ladder: bool, now: datetime) -> datetime:
    """The oldest trade a market's rune values may draw on."""
    floor = season_floor(season_state(now, seasons), ladder)
    return floor or now - timedelta(days=HISTORY_DAYS)


async def sold_rows(
    session: AsyncSession, market: MarketKey, since: datetime, names: Sequence[str]
) -> list[tuple[str, Listing]]:
    """Every completed Traderie sale of the named items (lower case) in a market since a moment.

    Traderie only, by the operator's choice (2026-11-27): the rune and goods values are
    Traderie's prices. diablo2.io's sales of a watched rune carry no game version and lag
    three days, and a d2jsp paste is priced in forum gold, so neither is a rune trade here.
    """
    query = (
        select(Item.name, Listing)
        .join(Item, Item.id == Listing.item_id)
        .where(
            func.lower(Item.name).in_(names),
            Listing.market_id.in_(await comparable_market_ids(session, market)),
            Listing.source == traderie.SOURCE,
            Listing.kind == "sold",
            Listing.observed_at >= since,
        )
    )
    return [(name, listing) for name, listing in (await session.execute(query)).all()]


async def rune_trades(session: AsyncSession, market: MarketKey, since: datetime) -> list[Trade]:
    """Every completed rune-for-rune sale in a market since a moment."""
    trades = []
    for name, listing in await sold_rows(session, market, since, rune_item_names()):
        rune = normalize_currency(name)
        day = listing.observed_at.date()
        trade = trade_from(rune, day, listing.quantity, listing.alternatives)
        if trade is not None:
            trades.append(trade)
    return trades


async def fit_market(
    session: AsyncSession, market: MarketKey, seasons: list[Season], now: datetime
) -> RuneFit:
    """Every rune's value in one market, day by day, from its start to today."""
    floor = model_floor(seasons, market.ladder, now)
    trades = await rune_trades(session, market, floor)
    breaks = reset_days(seasons, market.ladder)
    # In a thread: up to half a minute of arithmetic would hold up every other request.
    return await asyncio.to_thread(
        fit_runes, trades, SEED_RATES, until=now.date(), start=floor.date(), breaks=breaks
    )


@dataclass(frozen=True)
class Ask:
    """One way to get a rune: somebody has it, or wants another rune and pays in it."""

    listing: Listing
    value: float  # Ist per rune, at today's rune values.
    wanted: str | None = None  # For a bid, the rune its poster wants...
    offered: Alternative | None = None  # ...and what they pay, this rune included.
    each: bool = False  # An ask of several read as its price for each one: `priced_each`.


# "2 Gul for Ist + Mal" may mean the pair or each Gul. The lot reading is taken unless it
# is a discount deeper than LOT_DOUBT and the price for each one would be no further over
# the value than EACH_CEILING: an ask a little over the value is common, a deep cut rare.
LOT_DOUBT = 0.2
EACH_CEILING = 1.5


def priced_each(item: str, listing: Listing, rates: Mapping[str, float]) -> bool:
    """Whether an ask of several means its price for each one rather than for the lot.

    Some posters list how many they have and the price of one: "2 Gul for Ist + Mal" then
    reads as a 29% discount on the pair when it is Ist + Mal a Gul, over the value. The lot
    reading stands unless its cheapest alternative is more than `LOT_DOUBT` under the
    lot's value and the same price for one is at most `EACH_CEILING` times one's value.
    Only asks: a bid read per unit pays more, never less, so it hides no false discount.
    """
    unit = rates.get(item)
    if listing.kind != "ask" or listing.quantity <= 1 or not unit:
        return False
    price = unit_value(listing.alternatives, rates, "ask")
    if not price:
        return False
    return price < (1 - LOT_DOUBT) * unit * listing.quantity and price <= EACH_CEILING * unit


def lot_size(item: str, listing: Listing, rates: Mapping[str, float]) -> int:
    """How many of `item` a listing's price buys: one when `priced_each`, else the lot."""
    return 1 if priced_each(item, listing, rates) else max(listing.quantity, 1)


@dataclass(frozen=True)
class RuneAsks:
    cheapest: list[Ask]
    hidden: int  # Bait or joke prices left out.
    seen_at: datetime | None  # When a collector last saw the freshest of them.


def bid_offers(wanted: str, listing: Listing, rates: Mapping[str, float]) -> list[tuple[str, Ask]]:
    """A bid from the other side: "wants 2 Ist, has 5 Um" sells Um at 0.4 Ist each.

    Each alternative is its own offer, since whoever fills the bid picks one. A bundle is
    listed under its most valuable rune, its cost split in proportion to value, so that
    rune shows the whole bundle's discount. One holding anything but runes and goods is
    left out, as too roughly valued, and so is one paying in what it wants. A good counts
    only if `rates` has it, and the pages' rates hold no unmeasured good.
    """
    cost = alternative_value([(wanted, max(listing.quantity, 1))], rates)
    if not cost:
        return []
    cheapest: dict[str, Ask] = {}
    for alternative in listing.alternatives:
        lots = [(str(c), float(q)) for c, q in alternative]
        if any(c not in TRADED or c == wanted or q <= 0 for c, q in lots):
            continue
        worth = alternative_value(lots, rates)
        if not worth:
            continue
        main = max(lots, key=lambda lot: lot[1] * rates[lot[0]])[0]
        offer = Ask(listing, rates[main] * cost / worth, wanted, lots)
        if main not in cheapest or offer.value < cheapest[main].value:
            cheapest[main] = offer
    return list(cheapest.items())


def offers_by_rune(
    rows: Iterable[tuple[str, Listing]], rates: Mapping[str, float]
) -> dict[str, list[Ask]]:
    """Every way to get each rune, from asks and bids alike, valued in Ist per rune.

    A seller takes whichever alternative is offered, so an ask is worth its cheapest. An
    ask of several is priced for the lot unless `priced_each` says otherwise.
    """
    by_rune: dict[str, list[Ask]] = {}
    for name, listing in rows:
        if listing.kind == "bid":
            for rune, offer in bid_offers(normalize_currency(name), listing, rates):
                by_rune.setdefault(rune, []).append(offer)
            continue
        rune = normalize_currency(name)
        each = priced_each(rune, listing, rates)
        lot = 1 if each else listing.quantity
        value = unit_value(listing.alternatives, rates, "ask", lot)
        if value is not None and value > 0:
            by_rune.setdefault(rune, []).append(Ask(listing, value, each=each))
    return by_rune


def rank_asks(
    rows: Iterable[tuple[str, Listing]], rates: Mapping[str, float], limit: int | None = CHEAPEST
) -> dict[str, RuneAsks]:
    """Each rune's cheapest offers per rune, from asks and bids alike, bait left out; all
    of them when `limit` is None.

    A bait price ("Zod for 1 El") would top every list, so asks far from the rest of the
    rune's asks are dropped as the dashboard's lowest ask drops them, and counted.
    """
    ranked = {}
    for rune, asks in offers_by_rune(rows, rates).items():
        kept = set(drop_outliers([a.value for a in asks]))
        honest = sorted((a for a in asks if a.value in kept), key=lambda a: a.value)
        seen = max(a.listing.last_seen_at for a in asks)
        ranked[rune] = RuneAsks(honest[:limit], len(asks) - len(honest), seen)
    return ranked


def ask_affordable(ask: Ask, held: Mapping[str, int]) -> bool:
    """Whether `held` can take this offer: pay one of a seller's prices outright, or hand a
    buyer the runes they want."""
    if ask.wanted:
        return held.get(ask.wanted, 0) >= max(ask.listing.quantity, 1)
    return can_pay_any(ask.listing.alternatives, held)


def split_affordable(
    asks: Sequence[Ask], held: Mapping[str, int], limit: int = CHEAPEST
) -> tuple[list[Ask], list[Ask]]:
    """The `limit` cheapest offers `held` can take, then the `limit` cheapest of the rest,
    affordable or not, none listed twice. `asks` is cheapest first, as `rank_asks` gives."""
    affordable = [a for a in asks if ask_affordable(a, held)][:limit]
    taken = {id(a) for a in affordable}
    return affordable, [a for a in asks if id(a) not in taken][:limit]


# The runes worth hunting a bargain on: Mal and above, the mid and high runes.
HIGH_FROM = "mal"
HIGH_RUNES = frozenset(RUNES[RUNES.index(HIGH_FROM) :])
DISCOUNTS = 25
RUNE_SET = frozenset(RUNES)


@dataclass(frozen=True)
class Discount:
    """An open offer that hands you a Mal or higher for less than today's values say."""

    listing: Listing
    rune: str  # The most valuable rune you get.
    get: Alternative  # What you receive...
    pay: Alternative  # ...and what you hand over for it.
    ratio: float  # What you pay over what you get, at today's values: always under 1.


def bait_floors(
    rows: Iterable[tuple[str, Listing]], rates: Mapping[str, float]
) -> dict[str, float]:
    """Each rune's lowest honest price in Ist: below it, an offer is bait (as `rank_asks`)."""
    floors = {}
    for rune, asks in offers_by_rune(rows, rates).items():
        kept = drop_outliers([a.value for a in asks])
        if kept:
            floors[rune] = min(kept)
    return floors


def _sides(
    rune: str, listing: Listing, rates: Mapping[str, float]
) -> Iterable[tuple[Alternative, Alternative]]:
    """Each (get, pay) a listing allows: an ask sells its rune, a bid pays to get it. An
    ask `priced_each` sells one at its price."""
    lot: Alternative = [(rune, float(lot_size(rune, listing, rates)))]
    for alternative in listing.alternatives:
        other = [(normalize_currency(str(c)), float(q)) for c, q in alternative]
        yield (lot, other) if listing.kind == "ask" else (other, lot)


@dataclass(frozen=True)
class _Terms:
    """What every offer in one `discounts` call is judged against."""

    rates: Mapping[str, float]
    floors: Mapping[str, float]
    have: Mapping[str, float] | None


def _high_rune(get: Alternative, pay: Alternative, rates: Mapping[str, float]) -> str | None:
    """The best rune received, if it is Mal or higher, every lot is valued and something
    other than that rune is paid for it."""
    if not pay or any(c not in TRADED or c not in rates or q <= 0 for c, q in [*get, *pay]):
        return None
    got = [c for c, _ in get if c in RUNE_SET]
    if not got:
        return None
    top = max(got, key=rates.__getitem__)
    if top not in HIGH_RUNES or any(c == top for c, _ in pay):
        return None
    return top


def _discount(
    listing: Listing, get: Alternative, pay: Alternative, terms: _Terms
) -> Discount | None:
    """The offer as a discount, or None if it is not one, bait or unaffordable."""
    rates = terms.rates
    top = _high_rune(get, pay, rates)
    if top is None:
        return None
    if terms.have is not None and any(q > terms.have.get(c, 0) for c, q in pay):
        return None
    worth, cost = alternative_value(get, rates), alternative_value(pay, rates)
    if not worth or cost is None:
        return None
    ratio = cost / worth
    # The floor is the cheapest honest offer itself, priced another way round: a hair of
    # rounding must not push that offer under its own floor.
    if ratio >= 1 or rates[top] * ratio < terms.floors.get(top, 0) * (1 - 1e-9):
        return None
    return Discount(listing, top, get, pay, ratio)


def discounts(
    rows: Iterable[tuple[str, Listing]],
    rates: Mapping[str, float],
    have: Mapping[str, float] | None = None,
    limit: int = DISCOUNTS,
) -> list[Discount]:
    """Open offers that hand you a Mal or higher rune for less than today's values.

    A seller's ask ("Ber for 12 Ist") or a buyer's bid paid in the rune ("wants 12 Ist,
    pays a Ber") both count; measured goods may make up either side, and anything else,
    or a good with no value yet, rules the offer out. Each alternative is its own offer,
    since you pick which to pay. Given `have`, only what it can pay for is kept. Bait is
    left out as `rank_asks` leaves it out. Deepest discount first, then the highest rune.
    """
    rows = list(rows)
    terms = _Terms(rates, bait_floors(rows, rates), have)
    found = []
    for name, listing in rows:
        if listing.kind not in ("ask", "bid"):
            continue
        for get, pay in _sides(normalize_currency(name), listing, rates):
            offer = _discount(listing, get, pay, terms)
            if offer is not None:
                found.append(offer)
    found.sort(key=lambda d: (d.ratio, -rates[d.rune]))
    return found[:limit]


async def active_asks(
    session: AsyncSession,
    market: MarketKey,
    seen_since: datetime,
    names: Sequence[str] | None = None,
    posted_since: datetime | None = None,
) -> list[tuple[str, Listing]]:
    """Every ask and bid for the named items (runes, if none) seen up since `seen_since`
    and, given `posted_since`, posted or last edited since then."""
    query = (
        select(Item.name, Listing)
        .join(Item, Item.id == Listing.item_id)
        .where(
            func.lower(Item.name).in_(rune_item_names() if names is None else names),
            Listing.market_id.in_(await comparable_market_ids(session, market)),
            Listing.source == traderie.SOURCE,
            Listing.kind.in_(("ask", "bid")),
            Listing.last_seen_at >= seen_since,
        )
    )
    if posted_since is not None:
        query = query.where(Listing.observed_at >= posted_since)
    return [(name, listing) for name, listing in (await session.execute(query)).all()]


async def measured_markets(session: AsyncSession) -> list[MarketKey]:
    """The default market, then every other market the rates job has measured."""
    query = (
        select(Market)
        .join(CurrencyRate, CurrencyRate.market_id == Market.id)
        .where(CurrencyRate.source == "derived")
        .distinct()
        .order_by(Market.id)
    )
    found = [market_key(row) for row in (await session.execute(query)).scalars()]
    return [MarketKey(), *(m for m in found if m != MarketKey())]


def report(fit: RuneFit, rune: str, market: MarketKey, days: int = 14) -> list[str]:
    """One rune's value today and over the last `days`, as lines for a terminal."""
    path = fit.paths.get(rune)
    if not path:
        return [f"{market.label}: no rune trades stored yet; run `python -m d2_trader run rates`."]
    today, values = path[-1], fit.today()
    others = ", ".join(
        f"{today.value / values[r]:.3g} {r.title()}" for r in ("ber", "ist", "ohm") if r != rune
    )
    lines = [
        f"{rune.title()} · {market.label} · {today.day:%Y-%m-%d}",
        f"  {today.value:.2f} Ist  (95%: {today.low:.2f} to {today.high:.2f})  = {others}",
        f"  from {fit.trades} rune trades since {path[0].day:%Y-%m-%d}; "
        f"{fit.direct.get(rune, 0)} name {rune.title()}, the rest value it through the others",
        "",
        "  day          Ist    95% interval    trades naming it",
    ]
    lines += [
        f"  {p.day:%Y-%m-%d}  {p.value:6.2f}  {p.low:6.2f} to {p.high:6.2f}  {p.observations:4d}"
        for p in path[-days:]
    ]
    return lines
