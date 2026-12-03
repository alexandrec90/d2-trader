from d2_trader.markets import MarketKey


def test_default_market_is_pc_softcore_ladder_rotw():
    assert MarketKey().label == "PC · Softcore · Ladder · RotW"


def test_label_says_non_ladder_and_hardcore():
    assert MarketKey("PC", "hardcore", False, "lod").label == "PC · Hardcore · Non-Ladder · LoD"


def test_market_keys_compare_by_value():
    assert MarketKey() == MarketKey("PC", "softcore", True, "rotw")
    assert MarketKey() != MarketKey(ladder=False)
