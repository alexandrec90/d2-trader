"""A fingerprint of everything the pages show, so an open page knows when to redraw."""

import hashlib

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.models import (
    AlertRule,
    CurrencyRate,
    Holding,
    Listing,
    ListingVisit,
    SeasonRow,
    SourceRun,
    Watchlist,
    WatchItem,
)

# Each one moves when what a page shows moves: a job finishing, a price arriving, a rule
# firing (its last-fired time; the alert itself goes out as a push, not to a page), a rate or a date changing, a list or holdings being edited in another tab, or a
# listing being opened, which the offer tables mark as seen.
SIGNALS = (
    func.max(SourceRun.id),
    func.max(Listing.last_seen_at),
    func.count(Listing.id),
    func.max(AlertRule.last_fired_at),
    func.count(AlertRule.id),
    func.count(WatchItem.id),
    # Its "only if I can afford it" box, ticked in another tab. Ids, not a count: one
    # ticked and another unticked between two polls is a change too.
    func.sum(WatchItem.id).filter(WatchItem.only_affordable),
    func.count(Watchlist.id),
    func.max(SeasonRow.updated_at),
    func.max(CurrencyRate.updated_at),
    func.count(CurrencyRate.id),
    func.max(Holding.updated_at),
    func.count(Holding.id),
    func.max(ListingVisit.visited_at),
    func.count(ListingVisit.id),
)


async def data_version(session: AsyncSession) -> str:
    """Changes whenever anything a page could show has changed, and not otherwise."""
    values = [await session.scalar(select(signal)) for signal in SIGNALS]
    text = "|".join(str(value) for value in values)
    return hashlib.sha256(text.encode()).hexdigest()[:16]
