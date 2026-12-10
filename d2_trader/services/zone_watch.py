"""Which terror zones the operator wants a notification for, as picked on the Terror zones
page."""

from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.models import TerrorZoneWatch
from d2_trader.terror_zones import ZONE_KEYS


class UnknownZone(ValueError):
    """A pick that names no zone in `terror_zones.ZONES`."""


def read_picks(keys: Iterable[str]) -> set[str]:
    """The form's picks as zone keys. Raises `UnknownZone` for one that is no zone, so a
    stale form never quietly drops a pick."""
    picked = {key.strip() for key in keys if key.strip()}
    unknown = sorted(picked - ZONE_KEYS)
    if unknown:
        raise UnknownZone(f"No terror zone called {', '.join(unknown)}")
    return picked


async def watched_zones(session: AsyncSession) -> set[str]:
    return set((await session.execute(select(TerrorZoneWatch.zone))).scalars())


async def save_watched_zones(session: AsyncSession, keys: Iterable[str]) -> None:
    """Replace the picked zones with `keys`, which `read_picks` has checked."""
    await session.execute(delete(TerrorZoneWatch))
    session.add_all(TerrorZoneWatch(zone=key) for key in sorted(set(keys)))
    await session.flush()
