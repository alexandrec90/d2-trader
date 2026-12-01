"""Which terror zone reports are worth a notification, and what they say.

Online zones change every 30 minutes, on the hour and the half hour (UTC). A tracker
reading taken just after a change can still be the last slot's, with the zone that just
started shown as "next", so readings inside `settle` of a change are ignored: they would
announce a zone that is already up as if it were coming.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from d2_trader.sources.d2runewizard import TerrorZones

SLOT = timedelta(minutes=30)


@dataclass(frozen=True)
class ZoneAlert:
    zone: str
    watched: str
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
        if self.upcoming:
            return f"{self.zone}, from {self.starts_at:%H:%M} to {ends_at:%H:%M} UTC."
        return f"{self.zone}, until {ends_at:%H:%M} UTC."


def slot_start(now: datetime) -> datetime:
    return now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0)


def parse_watched(text: str) -> list[str]:
    """`TERROR_ZONE_WATCH`: comma separated, blanks dropped."""
    return [name.strip() for name in text.split(",") if name.strip()]


def watched_in(zone: str, watched: list[str]) -> str | None:
    """The first watched name inside the tracker's wording, ignoring case.

    The tracker names a zone by its areas ("Worldstone Keep, Throne of Destruction, and
    Worldstone Chamber"), so a watched area matches any zone that includes it.
    """
    lowered = zone.lower()
    return next((name for name in watched if name.lower() in lowered), None)


def zone_alerts(
    zones: TerrorZones, watched: list[str], now: datetime, settle: timedelta
) -> list[ZoneAlert]:
    """Alerts for watched zones, the coming one first. None while a change settles."""
    current_start = slot_start(now)
    if now - current_start < settle:
        return []
    readings = ((zones.next, current_start + SLOT, True), (zones.current, current_start, False))
    alerts = []
    for zone, starts_at, upcoming in readings:
        name = watched_in(zone, watched) if zone else None
        if zone and name:
            alerts.append(ZoneAlert(zone, name, starts_at, upcoming))
    return alerts
