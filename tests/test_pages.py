from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import text
from starlette.requests import Request

from d2_trader.models import Listing
from d2_trader.seasons import Phase
from d2_trader.services.rune_values import Ask
from d2_trader.web.pages import (
    PHASE_LABELS,
    get_session,
    humanize_delta,
    render,
    static_url,
    templates,
)

NOW = datetime(2026, 11, 6, tzinfo=UTC)


def offer_price(ask) -> str:
    template = templates.env.from_string(
        '{% import "_macros.html" as ui %}{{ ui.offer_price(ask) }}'
    )
    return template.render(ask=ask)


def test_an_ask_read_as_each_says_so_and_how_many_are_listed():
    listing = Listing(kind="ask", alternatives=[[["ist", 1.0], ["mal", 1.0]]], quantity=2)
    shown = offer_price(Ask(listing, 1.42, each=True))
    assert "each, read as per unit" in shown and "2 listed" in shown
    assert "for 2" not in shown


def test_an_ask_priced_for_the_lot_says_how_many_it_buys():
    listing = Listing(kind="ask", alternatives=[[["ist", 8.0]]], quantity=2)
    shown = offer_price(Ask(listing, 4.0))
    assert "for 2" in shown and "each" not in shown


def test_a_static_url_changes_when_its_file_does(tmp_path):
    # Regression: a fixed /static/app.css URL let browsers keep the old stylesheet.
    (tmp_path / "app.css").write_text("a {}", encoding="utf8")
    before = static_url("app.css", tmp_path)
    assert before.startswith("/static/app.css?v=")
    assert static_url("app.css", tmp_path) == before
    (tmp_path / "app.css").write_text("a { color: red }", encoding="utf8")
    assert static_url("app.css", tmp_path) != before


async def test_pages_link_their_assets_by_versioned_url(client):
    page = (await client.get("/")).text
    assert static_url("app.css") in page
    assert static_url("app.js") in page
    assert (await client.get(static_url("app.css"))).status_code == 200


def fake_request(sessions, query: bytes = b"") -> Request:
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions))
    scope = {"type": "http", "method": "GET", "path": "/", "headers": [], "app": app}
    return Request({**scope, "query_string": query, "router": None})


async def test_each_request_gets_a_working_session(sessions):
    async for session in get_session(fake_request(sessions)):
        assert (await session.execute(text("select 1"))).scalar_one() == 1


async def test_render_passes_flash_messages_to_the_page(sessions, client):
    # The flash lives in the layout, so render the layout itself: a page template here
    # ties the test to that page, and removing the Inbox's page once broke it.
    request = fake_request(sessions, b"error=nope&message=saved")
    async with sessions() as session:
        response = await render(request, session, "base.html")
    assert b"nope" in response.body
    assert b"saved" in response.body


def test_future_and_past_read_differently():
    assert humanize_delta(NOW + timedelta(days=3, hours=4), NOW) == "in 3d 4h"
    assert humanize_delta(NOW - timedelta(hours=2, minutes=5), NOW) == "2h 5m ago"


def test_short_spans_drop_the_larger_units():
    assert humanize_delta(NOW + timedelta(minutes=7), NOW) == "in 7m"


def test_an_unknown_date_says_so():
    assert humanize_delta(None, NOW) == "unknown"


def test_every_phase_has_a_label():
    assert set(PHASE_LABELS) == set(Phase)
