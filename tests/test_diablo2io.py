from datetime import UTC, datetime

import httpx

from d2_trader.sources.diablo2io import (
    BannerDate,
    fetch_banner,
    fetch_catalog,
    parse_banner,
    parse_item_index,
)
from d2_trader.sources.http import Pace, PoliteClient

NOW = datetime(2026, 11, 6, tzinfo=UTC)


def test_item_index_reads_names_and_dedupes():
    link = '<h3 class="z-sort-name"><a href="/uniques/justice-t766.html?sid=abc">Justice\'s Edge</a></h3>'
    entries = parse_item_index(link + link, "uniques")
    assert [(e.name, e.path) for e in entries] == [("Justice's Edge", "/uniques/justice-t766.html")]


def test_item_index_ignores_links_to_other_categories():
    link = '<h3 class="z-sort-name"><a href="/base/x-t1.html">Base</a></h3>'
    assert parse_item_index(link, "uniques") == []


BANNER = (
    "<p>Ladder Season 15 ends on the 9th of November , and Ladder Season 16 starts on the "
    "14th November at 0100 UTC .</p>"
)


def test_banner_gives_both_boundaries():
    assert parse_banner(BANNER, NOW) == [
        BannerDate(15, "end", datetime(2026, 11, 9, tzinfo=UTC)),
        BannerDate(16, "start", datetime(2026, 11, 14, 1, tzinfo=UTC)),
    ]


def test_banner_year_follows_the_nearest_date():
    late_december = datetime(2026, 12, 28, tzinfo=UTC)
    text = "Ladder Season 17 starts on the 3rd of January at 0100 UTC"
    assert parse_banner(text, late_december)[0].at.year == 2027


def test_no_banner_means_no_dates():
    assert parse_banner("<p>Nothing about seasons.</p>", NOW) == []


def test_an_unreadable_month_is_dropped():
    assert parse_banner("Ladder Season 15 ends on the 9th of Smarch", NOW) == []


def transport(pages):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=pages.get(request.url.path, ""))

    return httpx.MockTransport(handler)


def client(pages):
    return PoliteClient(user_agent="t", pace=Pace(0), transport=transport(pages))


async def test_fetch_catalog_walks_every_category():
    index = '<h3 class="z-sort-name"><a href="/misc/ber-t1.html">Ber</a></h3>'
    async with client({"/misc/": index}) as site:
        assert [e.name for e in await fetch_catalog(site)] == ["Ber"]


async def test_fetch_banner_reads_the_front_page():
    async with client({"/": BANNER}) as site:
        assert len(await fetch_banner(site, NOW)) == 2
