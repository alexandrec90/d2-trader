from d2_trader.models import Item, Notification, SourceRun, utcnow
from d2_trader.services.pricing import store_listings
from d2_trader.services.rates import set_manual_rate
from d2_trader.web import routes_admin
from d2_trader.web.routes_admin import (
    clear_rate,
    notifications,
    parse_moment,
    rates_context,
    read_notifications,
    save_rate,
    save_season,
    seasons_page,
    served_release,
    live,
    sources_page,
)


def test_each_url_reaches_its_handler():
    bound = {
        (method, route.path): route.endpoint
        for route in routes_admin.router.routes
        for method in route.methods
    }
    assert bound == {
        ("GET", "/notifications"): notifications,
        ("POST", "/notifications/read"): read_notifications,
        ("GET", "/api/live"): live,
        ("GET", "/api/release"): served_release,
        ("GET", "/seasons"): seasons_page,
        ("POST", "/seasons"): save_season,
        ("POST", "/rates"): save_rate,
        ("POST", "/rates/{currency}/clear"): clear_rate,
        ("GET", "/sources"): sources_page,
    }


def test_form_times_are_read_as_utc():
    assert parse_moment("2026-11-14T01:00").utcoffset().total_seconds() == 0
    assert parse_moment("") is None


async def test_inbox_empty_state(client):
    assert "Nothing yet" in (await client.get("/notifications")).text


async def seed_notification(sessions):
    async with sessions() as session, session.begin():
        session.add(
            Notification(
                kind="price", dedupe_key="k", title="Shako: alert reached", body="b", delivery={}
            )
        )


async def test_inbox_lists_and_clears(client, sessions):
    await seed_notification(sessions)
    assert "Shako: alert reached" in (await client.get("/notifications")).text
    assert (await client.get("/api/live")).json()["count"] == 1
    await client.post("/notifications/read")
    after = (await client.get("/api/live")).json()
    assert (after["count"], after["latest"]) == (0, None)


async def test_live_api_names_the_latest(client, sessions):
    await seed_notification(sessions)
    latest = (await client.get("/api/live")).json()["latest"]
    assert latest["title"] == "Shako: alert reached"


async def test_live_version_moves_when_data_does(client, sessions):
    before = (await client.get("/api/live")).json()["version"]
    assert (await client.get("/api/live")).json()["version"] == before
    await seed_notification(sessions)
    assert (await client.get("/api/live")).json()["version"] != before


async def test_the_market_page_never_mentions_forum_gold(client, sessions, make_listing):
    """Even with fg prices stored and fg pinned by hand: the dashboard is Traderie's."""
    now = utcnow()
    async with sessions() as session, session.begin():
        ber = Item(name="Ber", category="misc")
        session.add(ber)
        await session.flush()
        listing = make_listing("b", 125, currency="fg", source="d2jsp", observed_at=now)
        await store_listings(session, ber.id, [listing], now)
    await client.post("/rates", data={"currency": "fg", "value_ist": "0.1"})
    page = (await client.get("/market")).text.lower()
    assert "forum gold" not in page
    assert ">fg<" not in page and " fg" not in page
    assert "d2jsp" not in page


async def test_seasons_page_shows_the_calendar_and_how_resets_work(client):
    page = await client.get("/seasons")
    assert "Season 16" in page.text
    assert "How resets change prices here" in page.text


async def test_a_manual_date_is_saved_and_beats_a_sync(client):
    response = await client.post("/seasons", data={"number": "16", "starts_at": "2026-11-20T01:00"})
    assert "message=" in response.headers["location"]
    page = await client.get("/seasons")
    assert "Nov 20, 2026 01:00" in page.text
    assert "manual" in page.text


def rates_table(page):
    start = page.index('<table class="rates">')
    return page[start : page.index("</table>", start)]


async def test_the_market_page_lists_rates_but_not_forum_gold(client):
    table = rates_table((await client.get("/market")).text)
    assert "Ber" in table
    assert "fg" not in table


async def test_rates_context_names_each_rate_and_who_set_it(session):
    context = await rates_context(session)
    assert context["rates"]["ber"] > 0
    assert "fg" not in context["rates"]
    assert context["manual"] == set() and context["derived"] == []


async def test_rates_context_hides_a_pinned_fg_rate(session):
    await set_manual_rate(session, "fg", 0.1)
    assert "fg" not in (await rates_context(session))["manual"]


async def test_a_rate_can_be_set_and_cleared(client):
    saved = await client.post("/rates", data={"currency": "Ber", "value_ist": "14"})
    assert saved.headers["location"].startswith("/market?message=")
    assert "manual" in rates_table((await client.get("/market")).text)
    cleared = await client.post("/rates/ber/clear")
    assert cleared.headers["location"] == "/market"
    assert "manual" not in rates_table((await client.get("/market")).text)


async def test_ist_cannot_be_redefined(client):
    response = await client.post("/rates", data={"currency": "Ist", "value_ist": "2"})
    assert response.headers["location"].startswith("/market?error=")


async def test_there_is_no_import_page(client):
    assert (await client.get("/import")).status_code == 404
    assert 'href="/import"' not in (await client.get("/")).text


async def test_sources_page_shows_health_and_the_traderie_reason(client, sessions):
    async with sessions() as session, session.begin():
        session.add(
            SourceRun(job="traderie", status="disabled", detail="off", finished_at=utcnow())
        )
    page = await client.get("/sources")
    assert "disabled" in page.text
    assert "Terms of Service" in page.text
    assert "d2jsp" not in page.text
