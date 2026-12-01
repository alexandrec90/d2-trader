from datetime import UTC, datetime, timedelta

import pytest

from d2_trader.sources.d2runewizard import TerrorZones
from d2_trader.terror_zones import (
    ZoneAlert,
    parse_watched,
    slot_start,
    watched_in,
    zone_alerts,
)

WATCHED = ["Chaos Sanctuary", "Worldstone Keep", "Travincal", "Durance of Hate", "Catacombs"]
SETTLE = timedelta(minutes=3)
MID_SLOT = datetime(2026, 11, 30, 19, 51, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "start"),
    [
        (
            datetime(2026, 11, 30, 19, 51, 12, 5, tzinfo=UTC),
            datetime(2026, 11, 30, 19, 30, tzinfo=UTC),
        ),
        (datetime(2026, 11, 30, 19, 29, 59, tzinfo=UTC), datetime(2026, 11, 30, 19, 0, tzinfo=UTC)),
        (datetime(2026, 11, 30, 20, 0, tzinfo=UTC), datetime(2026, 11, 30, 20, 0, tzinfo=UTC)),
    ],
)
def test_slots_start_on_the_hour_and_the_half_hour(now, start):
    assert slot_start(now) == start


def test_the_watch_setting_is_comma_separated_and_forgiving():
    assert parse_watched(" Travincal, ,Chaos Sanctuary ,") == ["Travincal", "Chaos Sanctuary"]
    assert parse_watched("") == []


def test_a_watched_area_matches_a_zone_that_includes_it_whatever_the_case():
    zone = "Worldstone Keep, Throne of Destruction, and Worldstone Chamber"
    assert watched_in(zone, WATCHED) == "Worldstone Keep"
    assert watched_in("the chaos sanctuary", WATCHED) == "Chaos Sanctuary"


def test_an_unwatched_zone_matches_nothing():
    assert watched_in("Blood Moor and Den of Evil", WATCHED) is None


def test_a_watched_next_zone_is_announced_for_the_next_slot():
    [alert] = zone_alerts(TerrorZones("Blood Moor", "Travincal"), WATCHED, MID_SLOT, SETTLE)
    assert alert.upcoming
    assert alert.starts_at == datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    assert alert.title == "Terror zone next: Travincal"
    assert alert.body == "Travincal, from 20:00 to 20:30 UTC."


def test_a_watched_current_zone_is_announced_for_this_slot():
    [alert] = zone_alerts(TerrorZones("Catacombs", "Jail"), WATCHED, MID_SLOT, SETTLE)
    assert not alert.upcoming
    assert alert.starts_at == datetime(2026, 11, 30, 19, 30, tzinfo=UTC)
    assert alert.title == "Terror zone up now: Catacombs"
    assert alert.body == "Catacombs, until 20:00 UTC."


def test_both_watched_puts_the_coming_one_first():
    alerts = zone_alerts(TerrorZones("Catacombs", "Travincal"), WATCHED, MID_SLOT, SETTLE)
    assert [a.watched for a in alerts] == ["Travincal", "Catacombs"]


def test_nothing_watched_and_nothing_reported_send_nothing():
    assert zone_alerts(TerrorZones("Blood Moor", "Jail"), WATCHED, MID_SLOT, SETTLE) == []
    assert zone_alerts(TerrorZones(None, None), WATCHED, MID_SLOT, SETTLE) == []
    assert zone_alerts(TerrorZones("Travincal", None), [], MID_SLOT, SETTLE) == []


def test_a_reading_just_after_a_change_is_ignored():
    # At 20:01 the tracker may still show the 19:30 slot, with 20:00's zone as "next".
    just_changed = datetime(2026, 11, 30, 20, 1, tzinfo=UTC)
    assert zone_alerts(TerrorZones("Jail", "Travincal"), WATCHED, just_changed, SETTLE) == []
    settled = datetime(2026, 11, 30, 20, 3, tzinfo=UTC)
    assert zone_alerts(TerrorZones("Jail", "Travincal"), WATCHED, settled, SETTLE)


def test_next_then_now_for_the_same_slot_share_one_key():
    before = zone_alerts(TerrorZones("Jail", "Travincal"), WATCHED, MID_SLOT, SETTLE)
    during = zone_alerts(
        TerrorZones("Travincal", "Jail"), WATCHED, MID_SLOT + timedelta(minutes=15), SETTLE
    )
    assert before[0].key == during[0].key == "terror-zone:20261130T2000:travincal"


def test_the_same_zone_in_another_slot_is_a_new_key():
    first = ZoneAlert("Travincal", "Travincal", datetime(2026, 11, 30, 20, tzinfo=UTC), True)
    later = ZoneAlert("Travincal", "Travincal", datetime(2026, 12, 1, 9, 30, tzinfo=UTC), True)
    assert first.key != later.key
