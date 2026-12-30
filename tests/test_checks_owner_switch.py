"""checks/*.toml: a check that needs fresh listings is not measured while the collector is off."""

import tomllib
from pathlib import Path

CHECKS = Path(__file__).resolve().parents[1] / "checks"


def load(name: str) -> dict:
    return tomllib.loads((CHECKS / f"{name}.toml").read_text(encoding="utf-8"))


def test_a_check_that_counts_back_from_now_reads_the_collectors_switch():
    """On 2026-12-30 rune-prices-cube went red: the owner had the collector off since the
    23rd, so the 7 days it reads Sur's sales from held none, and it printed no number."""
    windowed = [p.stem for p in CHECKS.glob("*.toml") if "now() - interval" in str(load(p.stem))]
    assert "rune-prices-cube" in windowed
    for name in windowed:
        switch = " ".join(load(name).get("owner_switch", []))
        assert switch.endswith('checks/own_offers.py" switch'), name


def test_the_rune_price_bounds_are_what_the_owner_asked_for():
    assert load("rune-prices-cube")["measure"] == {
        "ber_over_two_sur": {"max": 1.05},
        "sur_over_its_ist_sales": {"min": 0.85, "max": 1.15},
    }
