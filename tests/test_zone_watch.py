"""The terror zones picked for a notification, as stored."""

import pytest
from sqlalchemy import select

from d2_trader.models import TerrorZoneWatch
from d2_trader.services.zone_watch import (
    UnknownZone,
    read_picks,
    save_watched_zones,
    watched_zones,
)

SEEDED = {"chaos-sanctuary", "worldstone-keep", "travincal", "durance-of-hate", "cathedral"}


def test_picks_are_read_as_zone_keys_and_blanks_dropped():
    assert read_picks(["travincal", " chaos-sanctuary ", "", "travincal"]) == {
        "travincal",
        "chaos-sanctuary",
    }
    assert read_picks([]) == set()


def test_a_pick_that_is_no_zone_is_refused_by_name():
    with pytest.raises(UnknownZone, match="nowhere"):
        read_picks(["travincal", "nowhere"])


async def test_the_zones_watched_before_the_page_are_seeded(session):
    assert await watched_zones(session) == SEEDED


async def test_saving_replaces_the_picks(session):
    await save_watched_zones(session, {"cow-level", "travincal"})
    assert await watched_zones(session) == {"cow-level", "travincal"}
    await save_watched_zones(session, set())
    assert await watched_zones(session) == set()


async def test_a_pick_is_stored_once(session):
    await save_watched_zones(session, ["travincal", "travincal"])
    rows = (await session.execute(select(TerrorZoneWatch))).scalars().all()
    assert [row.zone for row in rows] == ["travincal"]
