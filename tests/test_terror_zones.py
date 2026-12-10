import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from d2_trader.sources.d2runewizard import TerrorZones
from d2_trader.terror_zones import (
    EASTERN,
    ZONE_KEYS,
    ZONES,
    Zone,
    ZoneAlert,
    by_act,
    clock,
    eastern,
    slot_start,
    watched_in,
    zone_alerts,
    zones_in,
)

WATCHED = frozenset(
    {"chaos-sanctuary", "worldstone-keep", "travincal", "durance-of-hate", "cathedral"}
)
SETTLE = timedelta(minutes=3)
MID_SLOT = datetime(2026, 11, 30, 19, 51, tzinfo=UTC)
MIGRATION = next(
    (Path(__file__).resolve().parents[1] / "migrations" / "versions").glob(
        "*_add_terror_zone_watches.py"
    )
)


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


# --- the zone list ---------------------------------------------------------------------


def test_every_zone_has_its_own_key_and_an_act():
    assert len(ZONE_KEYS) == len(ZONES)
    assert all(zone.act in range(1, 6) and zone.areas for zone in ZONES)


def test_the_zones_are_grouped_by_act_in_the_games_order():
    acts = by_act()
    assert [act for act, _ in acts] == [1, 2, 3, 4, 5]
    assert sum(len(zones) for _, zones in acts) == len(ZONES)
    assert acts[0][1][0].name == "Blood Moor and Den of Evil"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Worldstone Keep, Throne of Destruction, and Worldstone Chamber", "worldstone-keep"),
        ("the chaos sanctuary", "chaos-sanctuary"),
        ("Cathedral and Catacombs", "cathedral"),
        ("Catacombs", "cathedral"),
        ("Tamoe Highland and The Pit", "the-pit"),
        ("Arreat Plateau and Pit of Acheron", "arreat-plateau"),
        ("Glacial Trail and Drifter Cavern", "glacial-trail"),
        ("Tal Rasha's Tombs and Tal Rasha's Chamber", "tal-rasha"),
        ("Ancient's Way and Icy Cellar", "ancients-way"),
    ],
)
def test_a_zone_is_recognised_by_any_of_its_areas(text, key):
    assert [zone.key for zone in zones_in(text)] == [key]


def test_an_area_inside_another_word_is_not_a_match():
    # "The Pit" is not Pit of Acheron's, nor "The Cave" Spider Cavern's.
    assert [z.key for z in zones_in("Pit of Acheron")] == ["arreat-plateau"]
    assert [z.key for z in zones_in("Spider Cavern")] == ["spider-forest"]


def test_wording_naming_no_zone_matches_none():
    assert zones_in("Somewhere new") == []


def test_a_reading_naming_two_zones_finds_both():
    assert {z.key for z in zones_in("Travincal and Chaos Sanctuary")} == {
        "travincal",
        "chaos-sanctuary",
    }


def test_only_a_picked_zone_is_watched():
    zone = watched_in("Worldstone Keep, Throne of Destruction, and Worldstone Chamber", WATCHED)
    assert isinstance(zone, Zone) and zone.key == "worldstone-keep"
    assert watched_in("Blood Moor and Den of Evil", WATCHED) is None
    assert watched_in("Travincal", frozenset()) is None


def test_the_seeded_picks_are_zones_of_the_list():
    """The migration writes its keys out, so a renamed key would seed a dead pick."""
    spec = importlib.util.spec_from_file_location("seed_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(module.SEED) == WATCHED
    assert set(module.SEED) <= ZONE_KEYS


# --- the clock -------------------------------------------------------------------------


def test_times_are_read_on_us_eastern_time():
    assert eastern(datetime(2026, 11, 30, 20, tzinfo=UTC)).tzinfo is EASTERN
    assert clock(datetime(2026, 11, 30, 20, tzinfo=UTC)) == "3:00 PM"
    assert clock(datetime(2026, 12, 1, 5, 30, tzinfo=UTC)) == "12:30 AM"
    assert clock(datetime(2026, 12, 1, 17, tzinfo=UTC)) == "12:00 PM"
    # Summer is daylight time: four hours behind, not five.
    assert clock(datetime(2026, 7, 1, 20, tzinfo=UTC)) == "4:00 PM"


# --- alerts ----------------------------------------------------------------------------


def test_a_watched_next_zone_is_announced_for_the_next_slot_in_eastern_time():
    [alert] = zone_alerts(TerrorZones("Blood Moor", "Travincal"), WATCHED, MID_SLOT, SETTLE)
    assert alert.upcoming
    assert alert.starts_at == datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    assert alert.title == "Terror zone next: Travincal"
    assert alert.body == "Travincal, from 3:00 PM to 3:30 PM EST."


def test_a_watched_current_zone_is_announced_for_this_slot_in_eastern_time():
    [alert] = zone_alerts(TerrorZones("Catacombs", "Jail"), WATCHED, MID_SLOT, SETTLE)
    assert not alert.upcoming
    assert alert.starts_at == datetime(2026, 11, 30, 19, 30, tzinfo=UTC)
    assert alert.title == "Terror zone up now: Cathedral and Catacombs"
    assert alert.body == "Catacombs, until 3:00 PM EST."


def test_a_summer_alert_says_daylight_time():
    summer = datetime(2026, 7, 1, 19, 51, tzinfo=UTC)
    [alert] = zone_alerts(TerrorZones("Jail", "Travincal"), WATCHED, summer, SETTLE)
    assert alert.body == "Travincal, from 4:00 PM to 4:30 PM EDT."


def test_both_watched_puts_the_coming_one_first():
    alerts = zone_alerts(TerrorZones("Catacombs", "Travincal"), WATCHED, MID_SLOT, SETTLE)
    assert [a.watched for a in alerts] == ["Travincal", "Cathedral and Catacombs"]


def test_nothing_watched_and_nothing_reported_send_nothing():
    assert zone_alerts(TerrorZones("Blood Moor", "Jail"), WATCHED, MID_SLOT, SETTLE) == []
    assert zone_alerts(TerrorZones(None, None), WATCHED, MID_SLOT, SETTLE) == []
    assert zone_alerts(TerrorZones("Travincal", None), frozenset(), MID_SLOT, SETTLE) == []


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
