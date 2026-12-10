"""Which terror zone reports are worth a notification, and what they say.

Online zones change every 30 minutes, on the hour and the half hour (UTC). A tracker
reading taken just after a change can still be the last slot's, with the zone that just
started shown as "next", so readings inside `settle` of a change are ignored: they would
announce a zone that is already up as if it were coming.

`ZONES` is every terror zone, which the Terror zones page lists for the operator to pick
from; the picks are stored (`services/zone_watch.py`). The tracker names a zone by its
areas ("Worldstone Keep, Throne of Destruction, and Worldstone Chamber"), so a zone is
recognised by any of its `areas` inside that wording. A reading naming no zone here sends
nothing: a zone a patch adds is added to `ZONES` before it can be picked.

Times in a notification are US Eastern, the operator's clock (2026-12-10).
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from d2_trader.sources.d2runewizard import TerrorZones

SLOT = timedelta(minutes=30)
EASTERN = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Zone:
    key: str  # Stored for a pick, so never renamed.
    act: int
    name: str
    areas: tuple[str, ...]  # Each distinct enough to name this zone alone.


ZONES: tuple[Zone, ...] = (
    Zone("blood-moor", 1, "Blood Moor and Den of Evil", ("Blood Moor", "Den of Evil")),
    Zone("cold-plains", 1, "Cold Plains and The Cave", ("Cold Plains", "The Cave")),
    Zone(
        "burial-grounds",
        1,
        "Burial Grounds, The Crypt and The Mausoleum",
        ("Burial Grounds", "The Crypt", "Mausoleum"),
    ),
    Zone("stony-field", 1, "Stony Field", ("Stony Field",)),
    Zone("dark-wood", 1, "Dark Wood and Underground Passage", ("Dark Wood", "Underground Passage")),
    Zone("black-marsh", 1, "Black Marsh and The Hole", ("Black Marsh", "The Hole")),
    Zone("forgotten-tower", 1, "The Forgotten Tower", ("Forgotten Tower", "Tower Cellar")),
    Zone("jail", 1, "Jail and Barracks", ("Jail", "Barracks")),
    Zone("cathedral", 1, "Cathedral and Catacombs", ("Cathedral", "Catacombs")),
    Zone("the-pit", 1, "Tamoe Highland and The Pit", ("Tamoe Highland", "The Pit")),
    Zone("tristram", 1, "Tristram", ("Tristram",)),
    Zone("cow-level", 1, "Moo Moo Farm", ("Moo Moo Farm", "Cow Level")),
    Zone("sewers", 2, "Lut Gholein Sewers", ("Lut Gholein Sewers", "Sewers")),
    Zone("rocky-waste", 2, "Rocky Waste and Stony Tomb", ("Rocky Waste", "Stony Tomb")),
    Zone("dry-hills", 2, "Dry Hills and Halls of the Dead", ("Dry Hills", "Halls of the Dead")),
    Zone("far-oasis", 2, "Far Oasis", ("Far Oasis", "Maggot Lair")),
    Zone(
        "lost-city",
        2,
        "Lost City, Valley of Snakes and Claw Viper Temple",
        ("Lost City", "Valley of Snakes", "Claw Viper Temple"),
    ),
    Zone("ancient-tunnels", 2, "Ancient Tunnels", ("Ancient Tunnels",)),
    Zone("arcane-sanctuary", 2, "Arcane Sanctuary", ("Arcane Sanctuary",)),
    Zone("tal-rasha", 2, "Tal Rasha's Tombs and Chamber", ("Tal Rasha",)),
    Zone("spider-forest", 3, "Spider Forest and Spider Cavern", ("Spider Forest", "Spider Cavern")),
    Zone("great-marsh", 3, "Great Marsh", ("Great Marsh",)),
    Zone(
        "flayer-jungle", 3, "Flayer Jungle and Flayer Dungeon", ("Flayer Jungle", "Flayer Dungeon")
    ),
    Zone(
        "kurast-bazaar",
        3,
        "Kurast Bazaar, Ruined Temple and Disused Fane",
        ("Kurast Bazaar", "Ruined Temple", "Disused Fane"),
    ),
    Zone("travincal", 3, "Travincal", ("Travincal",)),
    Zone("durance-of-hate", 3, "Durance of Hate", ("Durance of Hate",)),
    Zone(
        "outer-steppes",
        4,
        "Outer Steppes and Plains of Despair",
        ("Outer Steppes", "Plains of Despair"),
    ),
    Zone(
        "city-of-the-damned",
        4,
        "City of the Damned and River of Flame",
        ("City of the Damned", "River of Flame"),
    ),
    Zone("chaos-sanctuary", 4, "Chaos Sanctuary", ("Chaos Sanctuary",)),
    Zone(
        "bloody-foothills",
        5,
        "Bloody Foothills, Frigid Highlands and Abaddon",
        ("Bloody Foothills", "Frigid Highlands", "Abaddon"),
    ),
    Zone(
        "arreat-plateau",
        5,
        "Arreat Plateau and Pit of Acheron",
        ("Arreat Plateau", "Pit of Acheron"),
    ),
    Zone(
        "crystalline-passage",
        5,
        "Crystalline Passage and Frozen River",
        ("Crystalline Passage", "Frozen River"),
    ),
    Zone(
        "nihlathaks-temple",
        5,
        "Nihlathak's Temple and Temple Halls",
        ("Nihlathak", "Halls of Anguish", "Halls of Pain", "Halls of Vaught"),
    ),
    Zone(
        "glacial-trail", 5, "Glacial Trail and Drifter Cavern", ("Glacial Trail", "Drifter Cavern")
    ),
    Zone(
        "ancients-way",
        5,
        "Ancients' Way and Icy Cellar",
        ("Ancients' Way", "Ancient's Way", "Ancients Way", "Icy Cellar"),
    ),
    Zone(
        "worldstone-keep",
        5,
        "Worldstone Keep, Throne of Destruction and Worldstone Chamber",
        ("Worldstone Keep", "Throne of Destruction", "Worldstone Chamber"),
    ),
)
ZONE_KEYS = frozenset(zone.key for zone in ZONES)


def _pattern(area: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(area.lower())}\b")


_PATTERNS = tuple((zone, tuple(_pattern(a) for a in zone.areas)) for zone in ZONES)


def zones_in(text: str) -> list[Zone]:
    """Every zone the tracker's wording names, by any of its areas as whole words.

    Whole words, so "The Pit" is not found in "Pit of Acheron" nor "The Cave" in "Spider
    Cavern". Several when a reading names more than one zone.
    """
    lowered = text.lower()
    return [zone for zone, patterns in _PATTERNS if any(p.search(lowered) for p in patterns)]


def by_act() -> list[tuple[int, list[Zone]]]:
    """The zones grouped by act, in the game's order, for the page."""
    acts: dict[int, list[Zone]] = {}
    for zone in ZONES:
        acts.setdefault(zone.act, []).append(zone)
    return list(acts.items())


def eastern(at: datetime) -> datetime:
    return at.astimezone(EASTERN)


def clock(at: datetime) -> str:
    """'3:00 PM' on the operator's clock."""
    local = eastern(at)
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


@dataclass(frozen=True)
class ZoneAlert:
    zone: str  # The tracker's own wording.
    watched: str  # The picked zone's name.
    starts_at: datetime
    upcoming: bool

    @property
    def key(self) -> str:
        """One per zone per slot, so "next" and then "now" for the same slot send once."""
        return f"terror-zone:{self.starts_at:%Y%m%dT%H%M}:{self.zone.lower()}"

    @property
    def title(self) -> str:
        when = "next" if self.upcoming else "up now"
        return f"Terror zone {when}: {self.watched}"

    @property
    def body(self) -> str:
        ends_at = self.starts_at + SLOT
        zone_name = eastern(ends_at).tzname()  # EST, or EDT in summer.
        if self.upcoming:
            return f"{self.zone}, from {clock(self.starts_at)} to {clock(ends_at)} {zone_name}."
        return f"{self.zone}, until {clock(ends_at)} {zone_name}."


def slot_start(now: datetime) -> datetime:
    return now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0)


def watched_in(text: str, watched: frozenset[str] | set[str]) -> Zone | None:
    """The first picked zone the tracker's wording names, if any."""
    return next((zone for zone in zones_in(text) if zone.key in watched), None)


def zone_alerts(
    zones: TerrorZones, watched: frozenset[str] | set[str], now: datetime, settle: timedelta
) -> list[ZoneAlert]:
    """Alerts for picked zones (by key), the coming one first. None while a change settles."""
    current_start = slot_start(now)
    if now - current_start < settle:
        return []
    readings = ((zones.next, current_start + SLOT, True), (zones.current, current_start, False))
    alerts = []
    for text, starts_at, upcoming in readings:
        zone = watched_in(text, watched) if text else None
        if text and zone:
            alerts.append(ZoneAlert(text, zone.name, starts_at, upcoming))
    return alerts
