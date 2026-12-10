"""The Terror zones page: every zone, and a checkbox for each one picked."""

import re
from urllib.parse import unquote

import httpx

from d2_trader.services.zone_watch import watched_zones
from d2_trader.terror_zones import ZONES
from d2_trader.web import routes_zones
from d2_trader.web.app import create_app
from d2_trader.web.routes_zones import back, save_zones, zones_page


def test_the_page_and_its_form_are_routed():
    bound = {(m, r.path): r.endpoint for r in routes_zones.router.routes for m in r.methods}
    assert bound == {
        ("GET", "/terror-zones"): zones_page,
        ("POST", "/terror-zones"): save_zones,
    }


def test_back_redirects_with_an_error_ahead_of_a_message():
    assert back().headers["location"] == "/terror-zones"
    said = back(message="Watching 2 terror zones")
    assert said.status_code == 303
    assert unquote(said.headers["location"]) == "/terror-zones?message=Watching 2 terror zones"
    both = unquote(back(message="saved", error="bad").headers["location"])
    assert both == "/terror-zones?error=bad"


def checked(page):
    return set(re.findall(r'name="zone" value="([^"]+)" checked', page))


async def test_every_zone_is_listed_with_the_picked_ones_ticked(client):
    page = (await client.get("/terror-zones")).text
    assert page.count('type="checkbox" name="zone"') == len(ZONES)
    assert "Act 5" in page and "Moo Moo Farm" in page
    assert checked(page) == {
        "chaos-sanctuary",
        "worldstone-keep",
        "travincal",
        "durance-of-hate",
        "cathedral",
    }
    assert "5 of " in page and "US Eastern" in page


async def test_each_zone_is_a_toggle_chip_with_no_box_drawn(client):
    """The checkbox stays inside each chip for the form and the keyboard, but the chip is
    what is seen and clicked, lit when watched."""
    page = (await client.get("/terror-zones")).text
    assert page.count('<label class="zone-chip"><input type="checkbox"') == len(ZONES)
    css = (await client.get("/static/app.css")).text
    assert ".zone-chip input { position: absolute; opacity: 0;" in css
    assert ".zone-chip:has(input:checked)" in css


async def test_saving_the_form_replaces_the_picks(client, sessions):
    reply = await client.post("/terror-zones", data={"zone": ["cow-level", "tristram"]})
    assert reply.status_code == 303
    assert "Watching 2 terror zones" in unquote(reply.headers["location"])
    async with sessions() as session:
        assert await watched_zones(session) == {"cow-level", "tristram"}
    page = (await client.get("/terror-zones")).text
    assert checked(page) == {"cow-level", "tristram"}


async def test_unticking_every_box_watches_none(client, sessions):
    reply = await client.post("/terror-zones", data={})
    assert "Watching 0 terror zones" in unquote(reply.headers["location"])
    async with sessions() as session:
        assert await watched_zones(session) == set()


async def test_an_unknown_zone_saves_nothing_and_says_why(client, sessions):
    reply = await client.post("/terror-zones", data={"zone": ["travincal", "nowhere"]})
    assert "Nothing saved: No terror zone called nowhere" in unquote(reply.headers["location"])
    async with sessions() as session:
        assert "durance-of-hate" in await watched_zones(session)


async def test_switched_off_terror_zones_say_so(client, sessions, settings):
    assert "TERROR_ZONES_ENABLED=true" not in (await client.get("/terror-zones")).text
    off = create_app(sessions, settings.model_copy(update={"terror_zones_enabled": False}))
    transport = httpx.ASGITransport(app=off)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        page = (await http.get("/terror-zones")).text
    assert "TERROR_ZONES_ENABLED=true" in page
