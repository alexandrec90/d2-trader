import httpx
import pytest

from d2_trader.sources.d2runewizard import (
    PROVIDED_BY,
    TRACKER_URL,
    TerrorZones,
    fetch_tracker,
    parse_tracker,
)
from d2_trader.sources.http import Pace, PoliteClient, SourceBlocked

# The tracker's reply on 2026-11-30, 19:51 UTC, verbatim.
REPLY = {
    "current": "Blood Moor and Den of Evil",
    "next": "Arcane Sanctuary",
    "currentTerrorZone": {"zone": "Blood Moor and Den of Evil"},
    "nextTerrorZone": {"zone": "Arcane Sanctuary"},
}


def client(handler) -> PoliteClient:
    return PoliteClient(user_agent="test", pace=Pace(0), transport=httpx.MockTransport(handler))


def test_the_saved_reply_reads_both_zones():
    assert parse_tracker(REPLY) == TerrorZones("Blood Moor and Den of Evil", "Arcane Sanctuary")


def test_the_nested_form_is_enough_on_its_own():
    reply = {"currentTerrorZone": {"zone": "Travincal"}, "nextTerrorZone": {"zone": "Jail"}}
    assert parse_tracker(reply) == TerrorZones("Travincal", "Jail")


def test_a_next_zone_not_yet_reported_is_none():
    assert parse_tracker({"current": "Travincal", "next": ""}) == TerrorZones("Travincal", None)


def test_whitespace_around_a_zone_is_dropped():
    assert parse_tracker({"current": "  Travincal "}).current == "Travincal"


@pytest.mark.parametrize("reply", [{}, {"current": None, "next": 3}, {"nextTerrorZone": "x"}])
def test_a_reply_without_any_zone_is_a_changed_payload(reply):
    with pytest.raises(ValueError, match="no terror zone"):
        parse_tracker(reply)


def test_a_reply_that_is_not_an_object_is_a_changed_payload():
    with pytest.raises(ValueError, match="list"):
        parse_tracker(["Travincal"])


def test_the_link_back_is_the_tracker_page():
    assert PROVIDED_BY == "https://d2runewizard.com/terror-zone-tracker"


async def test_fetch_reads_the_tracker_endpoint():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="# content signals only\n")
        return httpx.Response(200, json=REPLY)

    async with client(handler) as site:
        zones = await fetch_tracker(site)
    assert zones.next == "Arcane Sanctuary"
    assert seen[-1] == TRACKER_URL


async def test_an_empty_reply_says_so():
    """Regression: the tracker's 200 with no body (2026-12-15) read as a JSON parse error."""

    def handler(request):
        return httpx.Response(200, text="")

    async with client(handler) as site:
        with pytest.raises(ValueError, match="answered 200 with an empty body"):
            await fetch_tracker(site)


async def test_a_refusal_stops_the_fetch():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        return httpx.Response(429)

    async with client(handler) as site:
        with pytest.raises(SourceBlocked):
            await fetch_tracker(site)
