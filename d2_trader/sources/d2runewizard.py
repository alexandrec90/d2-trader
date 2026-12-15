"""d2runewizard.com: the online terror zone, now and next, as players report it.

Its tracker API is open to integrations (https://d2runewizard.com/integration). The fair
use terms ask for three things, and this app keeps them: show a link back to
`PROVIDED_BY` wherever the data appears, poll no faster than the response's cache (30s
at least), and keep the data inside this app.

Why this source and not another, checked 2026-11-30:

- d2emu.com also shows the next zone, but its Terms forbid scraping and API access
  without its permission, and its page encodes the zone names against bots. Not used.
- The rotation in the game's own `desecratedzones.json` (seed, start time, zone order) is
  computable, but it is the *offline* plan: online it gave Cold Plains then Jail while
  Battle.net ran Blood Moor then Arcane Sanctuary. Online servers use their own seed.
"""

from dataclasses import dataclass

from d2_trader.sources.http import PoliteClient

SOURCE = "d2runewizard"
SITE = "https://d2runewizard.com"
TRACKER_URL = f"{SITE}/api/trackers/terror-zone"
PROVIDED_BY = f"{SITE}/terror-zone-tracker"


@dataclass(frozen=True)
class TerrorZones:
    """Each is the tracker's own wording, such as "Blood Moor and Den of Evil"."""

    current: str | None
    next: str | None


def _zone(data: dict, flat: str, nested: str) -> str | None:
    value = data.get(flat)
    if not isinstance(value, str):
        inner = data.get(nested)
        value = inner.get("zone") if isinstance(inner, dict) else None
    if not isinstance(value, str):
        return None
    return value.strip() or None


def parse_tracker(data: object) -> TerrorZones:
    """Read `current` and `next`, or their `...TerrorZone.zone` twins.

    Neither present is a changed payload, not a quiet half hour: it raises.
    """
    if not isinstance(data, dict):
        raise ValueError(f"d2runewizard replied with {type(data).__name__}, not an object")
    zones = TerrorZones(
        current=_zone(data, "current", "currentTerrorZone"),
        next=_zone(data, "next", "nextTerrorZone"),
    )
    if zones.current is None and zones.next is None:
        raise ValueError(f"no terror zone in d2runewizard's reply: keys {sorted(data)}")
    return zones


async def fetch_tracker(client: PoliteClient) -> TerrorZones:
    """Read the tracker once. An empty 200 is how it fails: it names the site, not a parser."""
    response = await client.get(TRACKER_URL)
    if not response.content.strip():
        raise ValueError(f"d2runewizard answered {response.status_code} with an empty body")
    return parse_tracker(response.json())
