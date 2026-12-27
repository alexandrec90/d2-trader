"""Built from the shape of real API responses, with seller details removed.

Everything here runs against saved shapes. No test reaches Traderie, on purpose: its
terms forbid automated access, and live collection is off unless the operator enables it.
"""

import httpx
import pytest

from d2_trader.markets import MarketKey
from d2_trader.sources.http import Pace, PoliteClient
from d2_trader.sources.traderie import (
    lot_size,
    RUNE_ITEM_IDS,
    UNDATED_LIMIT,
    ShapeChanged,
    alternatives_from,
    fetch_listings,
    find_item_id,
    in_market,
    listing_params,
    listing_url,
    parse_listings,
    poster,
)

MARKET = MarketKey("PC", "softcore", True, "rotw")
PROPS = [
    {"name": "Mode", "type": "string", "string": "softcore", "bool": False},
    {"name": "Platform", "type": "string", "string": "PC", "bool": False},
    {"name": "Game version", "type": "string", "string": "reign of the warlock", "bool": False},
    {"name": "Ladder", "type": "bool", "string": None, "bool": True},
    {"name": "Ethereal", "type": "bool", "string": None, "bool": True},
    {"name": "Rarity", "type": "string", "string": "superior", "bool": False},
]


def price(name, quantity, group=0):
    return {"name": name, "quantity": quantity, "group": group, "type": "runes"}


def raw_listing(**overrides):
    return {
        "id": "1002479569827",
        "item_id": "2712755593",
        "amount": 1,
        "updated_at": "2026-11-06T18:53:09.306Z",
        "prices": [price("Jah Rune", 4)],
        "properties": PROPS,
        **overrides,
    }


def test_params_filter_on_every_market_dimension():
    params = listing_params("1", MarketKey("PC", "hardcore", False, "lod"), "ask")
    assert params["prop_Platform"] == "PC"
    assert params["prop_Mode"] == "hardcore"
    assert params["prop_Ladder"] == "false"
    assert params["prop_Game version"] == "lord of destruction"


def test_each_kind_asks_for_its_own_listings():
    assert listing_params("1", MARKET, "sold")["completed"] == "true"
    assert listing_params("1", MARKET, "bid")["selling"] == "false"
    assert "completed" not in listing_params("1", MARKET, "ask")


def test_an_ask_leaves_out_they_want_listings():
    """Unfiltered, Traderie returned listing 1002606574735, which wants a Ber, as a Ber ask."""
    assert listing_params("1", MARKET, "ask")["selling"] == "true"


def test_parse_reads_a_listing():
    [listing] = parse_listings({"listings": [raw_listing()]}, MARKET, "ask")
    assert listing.external_id == "1002479569827"
    assert listing.alternatives == [[("jah", 4.0)]]
    assert listing.ethereal is True
    assert listing.quantity == 1
    assert listing.observed_at.year == 2026
    assert listing.attrs == {"rarity": "superior", "poster": None}


def test_a_listing_names_its_poster_in_its_seller_block():
    """Regression: the name was looked for at the top level and in a `user` block, which no
    real response has, so every listing was stored without one. Shape seen 2026-12-16."""
    seller = {"id": 1, "username": "Larzuk001", "discord": "private", "bio": "private"}
    raw = raw_listing(seller_id="1", seller=seller)
    for kind in ("ask", "bid", "sold"):
        [listing] = parse_listings({"listings": [raw]}, MARKET, kind)
        assert listing.attrs == {"rarity": "superior", "poster": "Larzuk001"}


def test_a_listing_without_a_readable_seller_has_no_poster():
    for raw in ({}, {"seller": None}, {"seller": "Larzuk001"}, {"seller": {"username": ""}}):
        assert poster(raw) is None


def test_a_listing_links_to_its_own_page_not_the_items():
    [listing] = parse_listings({"listings": [raw_listing()]}, MARKET, "ask")
    assert listing.url == "https://traderie.com/diablo2resurrected/listing/1002479569827"
    assert listing.url == listing_url(listing.external_id)


def test_groups_are_alternatives_and_lots_within_a_group_are_bundled():
    prices = [price("Mal Rune", 1, 0), price("Key of Terror", 2, 1), price("Vex Rune", 1, 1)]
    assert alternatives_from(prices) == [[("mal", 1.0)], [("key of terror", 2.0), ("vex", 1.0)]]


def test_make_offer_listings_carry_no_price_to_learn_from():
    assert parse_listings({"listings": [raw_listing(prices=None)]}, MARKET, "ask") == []
    assert parse_listings({"listings": [raw_listing(prices=[])]}, MARKET, "ask") == []


def test_a_listing_from_another_market_is_rejected():
    other = {"name": "Mode", "type": "string", "string": "hardcore", "bool": False}
    listing = raw_listing(properties=[other, *PROPS[1:]])
    assert parse_listings({"listings": [listing]}, MARKET, "ask") == []


def test_a_listing_can_span_platforms():
    props = {
        "Platform": "PC,playstation",
        "Mode": "softcore",
        "Ladder": True,
        "Game version": "reign of the warlock",
    }
    assert in_market(props, MARKET)


def test_a_missing_ladder_property_means_non_ladder():
    props = {"Platform": "PC", "Mode": "softcore", "Game version": "reign of the warlock"}
    assert not in_market(props, MARKET)
    assert in_market(props, MarketKey(ladder=False))


def test_zero_amount_is_read_as_one():
    [listing] = parse_listings({"listings": [raw_listing(amount=0)]}, MARKET, "sold")
    assert listing.quantity == 1


def test_a_stock_listings_price_buys_one():
    # Regression, listing 1002605054383: 2 Gul at Ist + Mal each was read as both for that.
    raw = raw_listing(amount=2, stock=True)
    [listing] = parse_listings({"listings": [raw]}, MARKET, "ask")
    assert listing.quantity == 1


def test_a_price_without_stock_buys_the_whole_lot():
    # Observed: "4 Gul for 1 Lo" has `stock: false`.
    for raw in (raw_listing(amount=4, stock=False), raw_listing(amount=4)):
        [listing] = parse_listings({"listings": [raw]}, MARKET, "ask")
        assert listing.quantity == 4


def test_empty_payloads_parse_to_nothing():
    assert parse_listings({}, MARKET, "ask") == []
    assert parse_listings({"listings": None}, MARKET, "ask") == []


def undated(**overrides):
    raw = raw_listing(**overrides)
    del raw["updated_at"]
    return raw


def test_a_listing_with_no_time_does_not_cost_the_others(caplog):
    """Regression, 2026-12-26: `KeyError: 'updated_at'` ended the rates and the goods runs,
    and neither stored anything."""
    raws = [undated(id="1"), raw_listing(id="2", updated_at=None), raw_listing(id="3")]
    [listing] = parse_listings({"listings": raws}, MARKET, "ask")
    assert listing.external_id == "3"
    assert "2 of 3 listings have no updated_at" in caplog.text


def test_a_few_undated_listings_alone_are_left_out():
    raws = [undated()] * (UNDATED_LIMIT - 1)
    assert parse_listings({"listings": raws}, MARKET, "ask") == []


def test_a_page_with_no_time_at_all_fails_naming_the_fields_and_no_value():
    raws = [undated(renamed_at="private")] * UNDATED_LIMIT
    with pytest.raises(ShapeChanged, match=r"amount, id, .*renamed_at") as failed:
        parse_listings({"listings": raws}, MARKET, "ask")
    assert "private" not in str(failed.value)


def test_rune_ids_cover_the_runes_that_carry_trades():
    assert {"ist", "ber", "jah", "zod"} <= set(RUNE_ITEM_IDS)


def fake_api(payload):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def client(payload):
    return PoliteClient(user_agent="t", pace=Pace(0), transport=fake_api(payload))


async def test_find_item_id_needs_an_exact_name():
    payload = {"items": [{"id": "1", "name": "Harlequin Crest Replica"}]}
    async with client(payload) as api:
        assert await find_item_id(api, "Harlequin Crest") is None


async def test_find_item_id_maps_a_catalog_rune_name():
    async with client({"items": [{"id": "9", "name": "Ber Rune"}]}) as api:
        assert await find_item_id(api, "Ber") == "9"


async def test_fetch_listings_parses_the_response():
    async with client({"listings": [raw_listing()]}) as api:
        [listing] = await fetch_listings(api, "1", MARKET, "sold")
    assert listing.kind == "sold"


def test_lot_size_is_one_where_the_price_is_per_item():
    assert lot_size({"amount": 2, "stock": True}) == 1
    assert lot_size({"amount": 3}) == 3
    assert lot_size({"amount": 0}) == 1
