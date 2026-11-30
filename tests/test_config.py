from pathlib import Path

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


def test_the_operators_terror_zones_are_watched_by_default():
    defaults = Settings(_env_file=None, database_url="x")
    assert defaults.terror_zones_enabled is True
    for zone in ("Chaos Sanctuary", "Worldstone Keep", "Travincal", "Durance of Hate"):
        assert zone in defaults.terror_zone_watch
    assert "Catacombs" in defaults.terror_zone_watch


def test_the_templates_quoted_watch_list_reads_as_the_default(monkeypatch):
    # dotenv-linter wants a value with spaces quoted; the quotes must not reach the setting.
    monkeypatch.delenv("TERROR_ZONE_WATCH", raising=False)
    template = Path(__file__).resolve().parents[1] / ".env.example"
    from_template = Settings(_env_file=template, database_url="x").terror_zone_watch
    assert from_template == Settings(_env_file=None, database_url="x").terror_zone_watch


def test_terror_zones_are_polled_no_faster_than_the_trackers_cache():
    # d2runewizard's fair use: never more often than its minimum cache TTL, 30s.
    assert Settings(_env_file=None, database_url="x").terror_zone_poll_minutes * 60 >= 30


def test_get_settings_is_cached():
    assert get_settings() is get_settings()
