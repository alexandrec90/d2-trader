"""Do the parsers still understand the real sites? Run by `scripts/e2e.py`, never in the suite.

A scraper's real failure mode is a site changing its markup, and no fixture can catch
that. These fetch live pages as the collectors do, within robots.txt and at a human pace.

Two tiers. Blizzard's news feed is a public feed behind CloudFront, so it is `ci_e2e`: the
PR Gate's E2E job fetches it from a hosted runner. diablo2.io stays `local`: it sits behind
Cloudflare, which may challenge a datacenter address with an honestly named client, and
it asks for a minute between requests, so it is fetched from this workstation, nightly,
and not from a runner on every merge. A challenge is an answer (`d2_trader/sources/http.py`),
so a runner it refused would be a red no fix could honestly clear.

d2runewizard.com's terror zone tracker is `ci_e2e` too: an open API meant for bots, which
run from servers, read once per run, well inside its fair use.

Traderie is absent on purpose: its terms forbid automated access, and this tier runs
unattended. So is d2jsp, whose rules forbid automation and which nothing here touches.
"""

from datetime import UTC, datetime

import pytest

from d2_trader.config import Settings
from d2_trader.sources import blizzard, d2runewizard, diablo2io
from d2_trader.sources.http import Pace, PoliteClient

# A runeword page, since those are the items that trade most often.
ITEM_PATH = "/runewords/harmony-t1234.html"

# No test here opens the database, and the checkout the nightly tier runs from has no
# `.env`. `Settings` requires a URL, so these name one that nothing reads; the user agent
# and the rest still come from the environment and `.env` where they exist.
NO_DATABASE = "postgresql+psycopg://unused@127.0.0.1:1/unused"


def live_settings() -> Settings:
    return Settings(database_url=NO_DATABASE)


def client(interval: float) -> PoliteClient:
    return PoliteClient(user_agent=live_settings().user_agent, pace=Pace(interval, jitter=0.5))


def test_the_live_tier_needs_no_database_url(monkeypatch, tmp_path):
    """Regression: the nightly local tier failed with `database_url Field required`."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("USER_AGENT", raising=False)
    monkeypatch.chdir(tmp_path)  # No `.env` here to supply one.
    assert live_settings().user_agent == Settings.model_fields["user_agent"].default
    assert isinstance(client(2.0), PoliteClient)


def test_the_live_tier_keeps_the_configured_user_agent(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USER_AGENT", "d2-trader/test")
    monkeypatch.chdir(tmp_path)
    assert live_settings().user_agent == "d2-trader/test"


@pytest.mark.ci_e2e
async def test_blizzard_still_publishes_a_readable_schedule():
    async with client(2.0) as site:
        dates, article = await blizzard.fetch_latest_schedule(site, datetime.now(UTC))
    assert article is not None, "no ladder season article on Blizzard's news page"
    assert dates, f"no schedule lines parsed from {article.url}"


@pytest.mark.ci_e2e
async def test_the_terror_zone_tracker_still_names_the_current_zone():
    async with client(2.0) as site:
        zones = await d2runewizard.fetch_tracker(site)
    assert zones.current, f"no current zone in d2runewizard's reply: {zones}"


@pytest.mark.local
async def test_diablo2io_item_pages_still_parse():
    async with client(2.0) as site:
        sales = await diablo2io.fetch_sold(site, ITEM_PATH)
    assert sales, f"no sales parsed from {ITEM_PATH}"
    assert all(s.market.platform for s in sales)


@pytest.mark.local
async def test_diablo2io_catalog_still_parses():
    async with client(2.0) as site:
        response = await site.get(f"{diablo2io.SITE}/runewords/")
    entries = diablo2io.parse_item_index(response.text, "runewords")
    assert len(entries) > 50, f"only {len(entries)} runewords parsed"
    assert any(e.name == "Enigma" for e in entries)
