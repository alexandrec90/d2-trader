"""Open rune and goods offers as the pages and the deal alerts see them.

The Market page reads offers through `open_offers` and values them with
`valuation_rates`; the rates job reads them the same way to find deals worth a
notification, so an alert and the page it links to never disagree about a price.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.config import Settings
from d2_trader.currency import GOODS, RUNES, normalize_currency
from d2_trader.goods import GoodsFit
from d2_trader.markets import MarketKey
from d2_trader.models import Listing, WatchItem
from d2_trader.rune_model import RuneFit
from d2_trader.seasons import Phase, SeasonState
from d2_trader.services.catalog import market_key
from d2_trader.services.holdings import load_holdings
from d2_trader.services.notify import Message, deliver
from d2_trader.services.rates import load_rates, manual_currencies
from d2_trader.services.rune_values import Ask, RuneAsks, active_asks, ask_affordable, rank_asks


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
class RuneDeal:
    """An open offer for a high rune far enough under the model's estimate to tell."""

    rune: str
    ask: Ask
    estimate: float  # Ist per rune, the model's line on the Market page.
    market: MarketKey

    @property
    def discount(self) -> float:
        return 1 - self.ask.value / self.estimate

    @property
    def key(self) -> str:
        """One per offer and rune; an edited listing is a new offer, and may send again."""
        listing = self.ask.listing
        return f"rune-deal:{listing.id}:{self.rune}:{listing.observed_at:%Y%m%dT%H%M}"

    @property
    def title(self) -> str:
        return f"{self.rune.title()} {self.discount:.0%} under estimate"

    @property
    def body(self) -> str:
        price = f"{self.ask.value:.2f} Ist each, estimate {self.estimate:.2f} Ist"
        who = f" Someone wanting {self.ask.wanted.title()} pays in it." if self.ask.wanted else ""
        return f"{price} ({self.market.label}).{who}"

    @property
    def url(self) -> str | None:
        """Through the dashboard, so the offer shows as seen on the pages that list it."""
        listing = self.ask.listing
        return f"/listings/{listing.id}/open" if listing.url else None


def runes_from(floor: str) -> frozenset[str]:
    """`floor` and every rune above it: "mal" is Mal to Zod."""
    rune = floor.strip().lower()
    if rune not in RUNES:
        raise ValueError(f"{floor!r} is not a rune")
    return frozenset(RUNES[RUNES.index(rune) :])


def rune_deals(
    asks: Mapping[str, RuneAsks],
    estimates: Mapping[str, float],
    market: MarketKey,
    floor: str,
    discount: float,
) -> list[RuneDeal]:
    """Offers for `floor` or higher at least `discount` under the estimate, best first.

    `asks` comes from `rank_asks`, so a bait price is already gone: a "Ber for 1 El" must
    not reach a phone. A rune with no estimate has nothing to be under.
    """
    found = []
    for rune in runes_from(floor):
        ranked, estimate = asks.get(rune), estimates.get(rune)
        if ranked is None or not estimate:
            continue
        for ask in ranked.cheapest:
            deal = RuneDeal(rune, ask, estimate, market)
            if deal.discount >= discount - 1e-9:
                found.append(deal)
    found.sort(key=lambda d: (-d.discount, -RUNES.index(d.rune)))
    return found


def deals_paused(state: SeasonState, ladder: bool) -> bool:
    """Ladder offers between seasons are stale stock that would look like bargains."""
    return ladder and state.phase is Phase.OFFSEASON


async def watched_currencies(session: AsyncSession, market: MarketKey) -> dict[str, bool]:
    """The items watched in one market, by currency key, and whether each notifies only
    what is affordable. On several watchlists, one that asks for every deal wins."""
    # Read afresh: the rates job runs for minutes, and a box may be unticked meanwhile.
    query = select(WatchItem).execution_options(populate_existing=True)
    watches = (await session.execute(query)).scalars()
    watched: dict[str, bool] = {}
    for watch in watches:
        if market_key(watch.market) == market:
            name = normalize_currency(watch.item.name)
            watched[name] = watched.get(name, True) and watch.only_affordable
    return watched


async def send_rune_deals(
    session: AsyncSession,
    settings: Settings,
    market: MarketKey,
    rates: Mapping[str, float],
    state: SeasonState,
    now: datetime,
) -> int:
    """Notify each new deal on a watched rune in one market, as the Market page values it.

    `rates` is `valuation_rates` for the market: the asks are ranked by it and each deal
    is measured against it, so a rune still at its seed has an estimate, and a pin wins
    over the model here as it does on the page. Returns how many were sent; an offer
    already notified is not sent again.

    Once the market has saved holdings, a watch left on "only if I can afford it" sends
    only a deal they can take (README, "Notifications"); with none saved, every deal is.
    """
    if not settings.rune_deals_enabled or deals_paused(state, market.ladder):
        return 0
    watched = await watched_currencies(session, market)
    if not watched:
        return 0
    rows = await open_offers(session, market, settings, now)
    asks = rank_asks(rows, rates, limit=None)
    deals = rune_deals(asks, rates, market, settings.rune_deal_floor, settings.rune_deal_discount)
    deals = [deal for deal in deals if deal.rune in watched]
    held = await load_holdings(session, market)
    if held:
        deals = [d for d in deals if not watched[d.rune] or ask_affordable(d.ask, held)]
    sent = 0
    for deal in deals:
        message = Message("rune_deal", deal.key, deal.title, deal.body, deal.url)
        sent += await deliver(session, message)
    return sent
