"""diablo2.io: the item catalog, and a second opinion on the calendar.

Only pages robots.txt allows: the category indexes and the front page. Its item pages'
sales are no longer read (2026-12-02): every price the app shows is Traderie's. The
catalog is why the app works without Traderie. Show "Data courtesy of diablo2.io"
wherever this data appears; the site asks that of users of its public API.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from d2_trader.sources.http import PoliteClient

SITE = "https://diablo2.io"
CATEGORIES = ("uniques", "runewords", "sets", "base", "misc")
MONTHS = "January February March April May June July August September October November December"
MONTH_NUMBERS = {name: i for i, name in enumerate(MONTHS.split(), start=1)}

ENDS_BANNER = re.compile(r"Ladder Season (\d+) ends on the (\d+)(?:st|nd|rd|th) of (\w+)")
STARTS_BANNER = re.compile(
    r"Ladder Season (\d+) starts on the (\d+)(?:st|nd|rd|th)(?: of)? (\w+) at (\d{2})(\d{2}) UTC"
)


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    path: str
    category: str


@dataclass(frozen=True)
class BannerDate:
    number: int
    kind: str  # "start" or "end"
    at: datetime


def parse_item_index(html: str, category: str) -> list[CatalogEntry]:
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    for link in soup.select("h3.z-sort-name a[href]"):
        path = str(link["href"]).split("?", 1)[0]
        if path.startswith(f"/{category}/"):
            entries[path] = CatalogEntry(link.get_text(strip=True), path, category)
    return list(entries.values())


def _banner_date(month: str, day: str, now: datetime, hour=0, minute=0) -> datetime | None:
    number = MONTH_NUMBERS.get(month)
    if number is None:
        return None
    # The banner gives no year, and a banner is always about the near future or past.
    candidates = [
        datetime(year, number, int(day), hour, minute, tzinfo=UTC)
        for year in (now.year - 1, now.year, now.year + 1)
    ]
    return min(candidates, key=lambda at: abs(at - now))


def parse_banner(html: str, now: datetime) -> list[BannerDate]:
    """The season dates in the front page's announcement, when it has one."""
    text = " ".join(BeautifulSoup(html, "html.parser").get_text(" ").split())
    text = text.replace(" ,", ",")
    dates = []
    for number, day, month in ENDS_BANNER.findall(text):
        at = _banner_date(month, day, now)
        if at:
            dates.append(BannerDate(int(number), "end", at))
    for number, day, month, hour, minute in STARTS_BANNER.findall(text):
        at = _banner_date(month, day, now, int(hour), int(minute))
        if at:
            dates.append(BannerDate(int(number), "start", at))
    return dates


async def fetch_catalog(client: PoliteClient) -> list[CatalogEntry]:
    entries = []
    for category in CATEGORIES:
        response = await client.get(f"{SITE}/{category}/")
        entries += parse_item_index(response.text, category)
    return entries


async def fetch_banner(client: PoliteClient, now: datetime) -> list[BannerDate]:
    return parse_banner((await client.get(f"{SITE}/")).text, now)
