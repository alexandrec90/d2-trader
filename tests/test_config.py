import pytest
from pydantic import ValidationError

from d2_trader.config import Settings, get_settings


def test_traderie_stays_off_unless_someone_decides_otherwise():
    # Its terms forbid automated access, so this default is a decision, not a preference.
    assert Settings(_env_file=None, database_url="x").traderie_enabled is False


def test_the_operators_own_offers_are_left_out_by_default():
    assert Settings(_env_file=None, database_url="x").traderie_username == "rakanishoes"


def test_user_agent_is_this_app_and_not_a_browser():
    agent = Settings(_env_file=None, database_url="x").user_agent
    assert agent.startswith("d2-trader/")
    assert "Mozilla" not in agent


def test_diablo2io_pace_matches_what_the_site_asks_for():
    assert Settings(_env_file=None, database_url="x").diablo2io_min_interval_s >= 60


def test_requests_are_spread_out_by_default():
    assert Settings(_env_file=None, database_url="x").pace_jitter > 0


def test_an_old_env_naming_the_retired_terror_zone_watch_still_starts():
    # Retired with d2runewizard's tracker (2026-12-18): a `.env` that still sets it is ignored.
    defaults = Settings(_env_file=None, database_url="x", terror_zones_enabled=True)
    assert not hasattr(defaults, "terror_zones_enabled")


def test_the_operators_rune_deals_are_mal_and_up_at_ten_percent_by_default():
    defaults = Settings(_env_file=None, database_url="x")
    assert defaults.rune_deals_enabled is True
    assert defaults.rune_deal_floor == "mal"
    assert defaults.rune_deal_discount == 0.10


def test_a_rune_deal_floor_is_read_as_a_rune_name():
    assert (
        Settings(_env_file=None, database_url="x", rune_deal_floor=" Ber ").rune_deal_floor == "ber"
    )


def test_a_rune_deal_floor_that_is_no_rune_fails_at_startup():
    with pytest.raises(ValidationError, match="RUNE_DEAL_FLOOR"):
        Settings(_env_file=None, database_url="x", rune_deal_floor="Mall")


def test_the_operators_poll_intervals_are_the_defaults():
    defaults = Settings(_env_file=None, database_url="x")
    assert defaults.traderie_poll_minutes == 30


def test_get_settings_is_cached():
    assert get_settings() is get_settings()
