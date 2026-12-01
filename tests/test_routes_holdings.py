"""The Holdings page: what the operator holds, per market."""

import re
from urllib.parse import unquote

from d2_trader.markets import MarketKey
from d2_trader.services.holdings import FIELD, load_holdings, save_holdings
from d2_trader.web import routes_holdings
from d2_trader.web.routes_holdings import (
    back_to,
    form_market,
    holdings_page,
    save_holdings_form,
)

MARKET_FIELDS = {"platform": "PC", "mode": "softcore", "ladder": "true", "version": "rotw"}


def test_the_page_and_its_form_are_routed():
    bound = {(m, r.path): r.endpoint for r in routes_holdings.router.routes for m in r.methods}
    assert bound == {
        ("GET", "/holdings"): holdings_page,
        ("POST", "/holdings"): save_holdings_form,
    }


def test_back_to_redirects_to_the_markets_page_with_an_error_ahead_of_a_message():
    plain = back_to(MarketKey())
    assert plain.status_code == 303
    assert plain.headers["location"].startswith("/holdings?")
    said = back_to(MarketKey(), message="saved holdings")
    assert unquote(said.headers["location"]).endswith("&message=saved holdings")
    both = back_to(MarketKey(), message="saved", error="bad count")
    location = unquote(both.headers["location"])
    assert location.endswith("&error=bad count") and "message=" not in location


def test_a_form_names_its_market_as_a_query_does():
    assert form_market(MARKET_FIELDS) == MarketKey()
    fields = {"platform": "PC", "mode": "hardcore", "ladder": "false", "version": "nonsense"}
    assert form_market(fields) == MarketKey(mode="hardcore", ladder=False)
    assert form_market({}) == MarketKey()


async def hold(sessions, held, market=None):
    async with sessions() as session:
        await save_holdings(session, MarketKey() if market is None else market, held)
        await session.commit()


async def test_the_form_shows_what_is_saved(client, sessions):
    await hold(sessions, {"pul": 15, "perfect amethyst": 2})
    page = (await client.get("/holdings")).text
    assert re.search(r'name="held:pul" value="15"', page)
    assert re.search(r'name="held:perfect amethyst" value="2"', page)
    assert re.search(r'name="held:ber" value=""', page)
    # The goods family with something held opens; one with nothing stays folded.
    assert re.search(r'<details class="holding-group" open[^>]*>\s*<summary>Gems</summary>', page)
    assert re.search(r'<details class="holding-group" >\s*<summary>Keys</summary>', page)


async def test_saved_holdings_link_to_the_discounts_they_can_pay_for(client, sessions):
    assert "See the discounts you can afford" not in (await client.get("/holdings")).text
    await hold(sessions, {"ist": 4})
    page = (await client.get("/holdings")).text
    query = "platform=PC&amp;mode=softcore&amp;ladder=true&amp;version=rotw"
    assert f'<a href="/market?{query}#discounts">See the discounts you can afford</a>' in page
    assert "Mal and above" in page


async def test_a_group_the_page_opens_does_not_pause_live_updates(client, sessions):
    """Regression: the Runes group is always open, and any open <details> paused the live
    redraw, so the page sat at "update waiting" until reloaded by hand."""
    await hold(sessions, {"perfect amethyst": 2})
    page = (await client.get("/holdings")).text
    opened = re.findall(r'<details class="holding-group" ([^>]*)>\s*<summary>([^<]+)<', page)
    by_title = {title: attrs for attrs, title in opened}
    assert by_title["Runes"] == "open data-keeps-live"
    assert by_title["Gems"] == "open data-keeps-live"
    assert by_title["Keys"] == ""  # Folded: one opened by hand still pauses.


async def test_saving_holdings_tells_an_open_page_to_redraw(client):
    before = (await client.get("/api/live")).json()["version"]
    await client.post("/holdings", data={**MARKET_FIELDS, f"{FIELD}pul": "15"})
    assert (await client.get("/api/live")).json()["version"] != before


async def test_the_form_saves_and_comes_back_to_its_market(client, sessions):
    form = {**MARKET_FIELDS, "ladder": "false", f"{FIELD}pul": "15", f"{FIELD}vex": "4"}
    form[f"{FIELD}ber"] = ""
    response = await client.post("/holdings", data=form)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/holdings?platform=PC&mode=softcore&ladder=false&version=rotw")
    assert "Holdings saved" in unquote(location)
    async with sessions() as session:
        assert await load_holdings(session, MarketKey(ladder=False)) == {"pul": 15, "vex": 4}
        assert await load_holdings(session, MarketKey()) == {}


async def test_a_bad_count_saves_nothing_and_says_why(client, sessions):
    await hold(sessions, {"pul": 15})
    form = {**MARKET_FIELDS, f"{FIELD}pul": "3", f"{FIELD}vex": "1.5"}
    location = (await client.post("/holdings", data=form)).headers["location"]
    assert "Nothing saved: Vex: '1.5' is not a whole number" in unquote(location)
    async with sessions() as session:
        assert await load_holdings(session, MarketKey()) == {"pul": 15}


async def test_the_saved_message_is_shown(client):
    page = (await client.get("/holdings?message=Holdings+saved")).text
    assert 'role="status">Holdings saved<' in page


async def test_the_form_carries_the_market(client):
    page = (await client.get("/holdings?mode=hardcore&ladder=false")).text
    form = page[page.index('<form method="post" action="/holdings"') :]
    form = form[: form.index("</form>")]
    for name, value in [("mode", "hardcore"), ("ladder", "false"), ("version", "rotw")]:
        assert f'name="{name}" value="{value}"' in form
