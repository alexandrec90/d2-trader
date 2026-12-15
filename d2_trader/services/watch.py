"""Watchlists and their alert rules, and judging those rules against the market."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from d2_trader.alerts import DIRECTIONS, METRICS, Decision, RuleState, evaluate
from d2_trader.config import Settings
from d2_trader.currency import alternative_value, format_in, format_like, format_range
from d2_trader.markets import MarketKey
from d2_trader.models import AlertRule, Listing, Watchlist, WatchItem
from d2_trader.services.offers import not_mine
from d2_trader.stats import drop_outliers
from d2_trader.forum_gold import Valuation
from d2_trader.seasons import SeasonState
from d2_trader.services.calendar import current_state, load_seasons
from d2_trader.services.catalog import get_or_create_market, market_key
from d2_trader.services.fg_rates import valuation_for
from d2_trader.services.holdings import can_pay_any, held_value, load_holdings
from d2_trader.services.notify import Message, deliver
from d2_trader.services.pricing import Freshness, MarketView, PriceQuery, market_view


async def list_watchlists(session: AsyncSession) -> list[Watchlist]:
    query = (
        select(Watchlist)
        .options(selectinload(Watchlist.entries))
        .order_by(Watchlist.created_at, Watchlist.id)
    )
    return list((await session.execute(query)).scalars().unique())


async def add_watch(
    session: AsyncSession, watchlist_id: int, item_id: int, key: MarketKey, ethereal: bool | None
) -> WatchItem:
    market = await get_or_create_market(session, key)
    query = select(WatchItem).where(
        WatchItem.watchlist_id == watchlist_id,
        WatchItem.item_id == item_id,
        WatchItem.market_id == market.id,
        WatchItem.ethereal.is_(ethereal) if ethereal is None else WatchItem.ethereal == ethereal,
    )
    existing = (await session.execute(query)).scalars().first()
    if existing:
        return existing
    watch = WatchItem(
        watchlist_id=watchlist_id, item_id=item_id, market_id=market.id, ethereal=ethereal
    )
    session.add(watch)
    await session.flush()
    await session.refresh(watch)
    return watch


async def get_watch(session: AsyncSession, watch_id: int) -> WatchItem | None:
    query = (
        select(WatchItem).where(WatchItem.id == watch_id).execution_options(populate_existing=True)
    )
    return (await session.execute(query)).scalars().first()


async def enabled_watches(session: AsyncSession) -> list[WatchItem]:
    query = select(WatchItem).order_by(WatchItem.id).execution_options(populate_existing=True)
    return list((await session.execute(query)).scalars())


def query_for(watch: WatchItem) -> PriceQuery:
    return PriceQuery(watch.item_id, market_key(watch.market), watch.ethereal)


async def view_for(
    session: AsyncSession,
    watch: WatchItem,
    state: SeasonState,
    now: datetime,
    settings: Settings,
) -> tuple[MarketView, Valuation]:
    wanted = query_for(watch)
    seasons = await load_seasons(session)
    valuation = await valuation_for(session, watch.market_id, wanted.market, seasons, now)
    fresh = Freshness(
        stale_after=timedelta(hours=settings.ask_stale_hours),
        max_age=timedelta(hours=settings.listing_max_age_hours),
    )
    view = await market_view(session, wanted, state, valuation, now, fresh)
    return view, valuation


def threshold_in_ist(rule: AlertRule, rates: dict[str, float]) -> float | None:
    """Rules keep the currency they were written in, so a rate change moves them with it."""
    return alternative_value([(rule.threshold_currency, rule.threshold_amount)], rates)


def describe_rule(rule: AlertRule) -> str:
    currency = rule.threshold_currency.title()
    return (
        f"{METRICS[rule.metric]} {DIRECTIONS[rule.direction]} {rule.threshold_amount:g} {currency}"
    )


def _rule_state(rule: AlertRule, threshold: float) -> RuleState:
    return RuleState(
        direction=rule.direction,
        threshold=threshold,
        armed=rule.armed,
        enabled=rule.enabled,
        cooldown_hours=rule.cooldown_hours,
        last_fired_at=rule.last_fired_at,
    )


def alert_message(
    watch: WatchItem, rule: AlertRule, view: MarketView, value: float, rates, now: datetime
) -> Message:
    market = market_key(watch.market)
    unit = rule.threshold_currency  # Everything in the unit the rule was written in.
    lines = [f"{describe_rule(rule)}: now {format_in(value, unit, rates)} on {market.label}."]
    fair = view.summary.fair
    if fair:
        fair_range = format_range(fair.low, fair.high, rates, unit)
        lines.append(f"Fair range {fair_range} ({view.summary.basis}, {fair.samples} samples).")
    if view.note:
        lines.append(view.note)
    return Message(
        kind="price",
        dedupe_key=f"rule:{rule.id}:{now:%Y%m%dT%H%M}",
        title=f"{watch.item.name}: alert reached",
        body=" ".join(lines),
        url=f"/watch/{watch.id}",
    )


async def judge_rule(
    rule: AlertRule,
    view: MarketView,
    rates: dict[str, float],
    now: datetime,
    budget: float | None = None,
) -> tuple[Decision, float | None]:
    """Decide one rule and update its stored state. Sending is the caller's business.

    `budget` is what the holdings are worth in Ist, None when none are saved or the watch
    notifies whatever the operator can afford. A buying
    rule ("at or below") that would fire at a price over it does not, and stays armed to
    fire once it is affordable. A rule watching a price rise is about selling, so a
    budget has nothing to say about it.
    """
    threshold = threshold_in_ist(rule, rates)
    if threshold is None:
        rule.last_reason = f"no rate for {rule.threshold_currency}"
        return Decision(False, rule.armed, rule.last_reason), None
    value = view.summary.metric(rule.metric)
    decision = evaluate(_rule_state(rule, threshold), value, now, view.window.closed)
    buying = rule.direction == "at_or_below"
    if decision.fire and buying and value is not None and budget is not None and value > budget:
        decision = Decision(False, True, "reached, but more than your holdings are worth")
    rule.armed = decision.armed
    rule.last_reason = decision.reason
    if decision.fire:
        rule.last_fired_at = now
    return decision, value


@dataclass(frozen=True)
class WatchDeal:
    """An open ask on a watched item far enough under its estimated price to tell."""

    listing: Listing
    value: float  # Ist, as the dashboard values the ask.
    estimate: float  # Ist, the dashboard's "Estimated price".

    @property
    def discount(self) -> float:
        return 1 - self.value / self.estimate

    @property
    def key(self) -> str:
        """One per offer, however many watches hold it; an edited listing may send again."""
        return f"watch-deal:{self.listing.id}:{self.listing.observed_at:%Y%m%dT%H%M}"


def watch_deals(
    asks: Iterable[tuple[Listing, float]],
    sold: Iterable[float],
    estimate: float | None,
    discount: float,
) -> list[WatchDeal]:
    """Asks at least `discount` under `estimate`, cheapest first.

    A bait price ("Shako for 1 Ist") is judged against the asks and this window's sales
    together, as the dashboard's lowest ask drops it: an item has too few asks of its own
    for them alone to say what is far from the rest.
    """
    if not estimate:
        return []
    asks = list(asks)
    kept = set(drop_outliers([v for _, v in asks] + [v for v in sold if v > 0]))
    found = [
        WatchDeal(listing, value, estimate)
        for listing, value in asks
        if value > 0 and value in kept
    ]
    return sorted((d for d in found if d.discount >= discount - 1e-9), key=lambda d: d.value)


def deal_message(watch: WatchItem, deal: WatchDeal, rates: dict[str, float]) -> Message:
    market = market_key(watch.market)
    price = format_like(deal.value, deal.estimate, rates)
    estimate = format_like(deal.estimate, deal.estimate, rates)
    listing = deal.listing
    return Message(
        kind="watch_deal",
        dedupe_key=deal.key,
        title=f"{watch.item.name} {deal.discount:.0%} under estimate",
        body=f"Asking {price}, estimate {estimate} ({market.label}).",
        # Through the dashboard, so the offer shows as seen; the watch when it has no page.
        url=f"/listings/{listing.id}/open" if listing.url else f"/watch/{watch.id}",
    )


async def send_watch_deals(
    session: AsyncSession,
    settings: Settings,
    watch: WatchItem,
    view: MarketView,
    rates: dict[str, float],
    held: Mapping[str, int] | None = None,
) -> int:
    """Notify each new deal on one watch. Returns how many were sent.

    A closed ladder market has only last season's leftovers, which would look like
    bargains, so it sends nothing; nor does an offer the operator posted. Given saved
    holdings, nor does an offer they cannot pay any price of.
    """
    if not settings.watch_deals_enabled or view.window.closed:
        return 0
    estimate = view.summary.estimate.value if view.summary.estimate else None
    sold = [q.value for q in view.quotes if q.kind == "sold"]
    mine = not_mine([("", listing) for listing, _ in view.open_asks], settings.traderie_username)
    theirs = {listing.id for _, listing in mine}
    asks = [(listing, value) for listing, value in view.open_asks if listing.id in theirs]
    deals = watch_deals(asks, sold, estimate, settings.watch_deal_discount)
    if held:  # After the bait check, which needs every ask, affordable or not.
        deals = [d for d in deals if can_pay_any(d.listing.alternatives, held)]
    sent = 0
    for deal in deals:
        sent += await deliver(session, deal_message(watch, deal, rates))
    return sent


async def evaluate_all(session: AsyncSession, settings: Settings, now: datetime) -> int:
    """Run every rule, and look for deals, against the current market.

    Returns how many notifications went out.
    """
    state, _ = await current_state(session, now)
    holdings: dict[MarketKey, dict[str, int]] = {}
    fired = 0
    for watch in await enabled_watches(session):
        rules = [r for r in watch.rules if r.enabled]
        if not rules and not settings.watch_deals_enabled:
            continue
        view, valuation = await view_for(session, watch, state, now, settings)
        rates = valuation.rates
        market = market_key(watch.market)
        if market not in holdings:
            holdings[market] = await load_holdings(session, market)
        # No filter when the watch asks for none, or when nothing is saved for the market,
        # as on the Market page.
        held = holdings[market] if watch.only_affordable else {}
        budget = held_value(held, rates) if held else None
        for rule in rules:
            decision, value = await judge_rule(rule, view, rates, now, budget)
            if decision.fire and value is not None:
                await deliver(session, alert_message(watch, rule, view, value, rates, now))
                fired += 1
        fired += await send_watch_deals(session, settings, watch, view, rates, held)
    return fired
