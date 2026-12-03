"""Runtime settings, read from the environment and `.env`. See `.env.example`."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from d2_trader.currency import RUNES


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str

    # Off in code, so a fresh clone sends Traderie nothing. Its Terms of Service forbid
    # automated access; the operator turns it on in `.env`. See README, "Data sources".
    traderie_enabled: bool = False
    diablo2io_enabled: bool = True

    # Honest on purpose. A source that refuses this client is recorded as blocked; it is
    # never retried under a browser's name.
    user_agent: str = "d2-trader/0.1 (personal price tracker)"

    traderie_min_interval_s: float = 5.0
    # diablo2.io asks for 60s between requests to its public API; its pages get the same.
    diablo2io_min_interval_s: float = 60.0
    blizzard_min_interval_s: float = 5.0
    # Each gap is stretched by a random 0-100% on top of its minimum, so Traderie sees one
    # request every 5-10 seconds rather than a metronome.
    pace_jitter: float = 1.0

    # Watched items' listings, every 30 minutes by the operator's choice (2026-12-02).
    traderie_poll_minutes: int = 30
    season_poll_hours: int = 6
    catalog_poll_days: int = 7
    # Rune trades and the rune asks the Market page lists. Hourly by the operator's choice
    # (2026-11-23): a cheap ask sells within minutes, so one fetched 12 hours ago is gone.
    rates_poll_hours: int = 1
    # Gems, shards, keys and the like: about 90 requests a market, more than twice what the
    # runes cost, so less often. Their offers on the Market page are up to this old.
    goods_poll_hours: int = 3

    # How long an ask stays live after a collector last saw it.
    ask_stale_hours: int = 6
    # The oldest an open ask or bid may be, by when it was posted or last edited, and
    # still count. Traderie keeps listings up for months; a 271-day-old ask still shown
    # is a price nobody has moved to, not today's market. The operator's choice (2026-11-25).
    listing_max_age_hours: int = 24

    # The operator's own Traderie username (2026-11-26): offers they posted are not
    # offers they can take, so the Market page leaves them out. Empty keeps all.
    traderie_username: str = "rakanishoes"

    # Terror zones, from d2runewizard.com's open tracker API (README, "Data sources").
    terror_zones_enabled: bool = True
    # Zones change every 30 minutes, so two checks a slot, by the operator's choice
    # (2026-12-02). Its cache lives 30s to a few minutes; the next zone is known for most
    # of a slot.
    terror_zone_poll_minutes: int = 15
    # A reading this soon after a change may still be the last slot's.
    terror_zone_settle_minutes: int = 3
    d2runewizard_min_interval_s: float = 5.0
    # Comma separated; each matches any zone whose name contains it. The operator's choice
    # (2026-11-30): the zones worth dropping everything for.
    terror_zone_watch: str = "Chaos Sanctuary,Worldstone Keep,Travincal,Durance of Hate,Catacombs"

    # Rune deals, the operator's ask (2026-12-01): after each rates run, a notification for
    # every open offer of `rune_deal_floor` or higher at least `rune_deal_discount` under
    # the model's estimate, once per offer. Bait prices never count (README, "Notifications").
    rune_deals_enabled: bool = True
    rune_deal_floor: str = "mal"
    rune_deal_discount: float = 0.10

    # Watch deals, the operator's ask (2026-12-02): after each price run, a notification
    # for every open ask on a watched item at least `watch_deal_discount` under its
    # estimated price, once per offer. Bait prices never count (README, "Notifications").
    watch_deals_enabled: bool = True
    watch_deal_discount: float = 0.10

    discord_webhook_url: str | None = None
    ntfy_url: str | None = None

    @field_validator("rune_deal_floor")
    @classmethod
    def _a_rune(cls, value: str) -> str:
        """A typo fails at startup, not silently at every rates run."""
        rune = value.strip().lower()
        if rune not in RUNES:
            raise ValueError(f"RUNE_DEAL_FLOOR must be a rune name, such as mal; got {value!r}")
        return rune


@lru_cache
def get_settings() -> Settings:
    return Settings()
