"""What "the same market" means. Prices are only comparable inside one of these."""

from dataclasses import dataclass

PLATFORMS = ("PC", "playstation", "xbox", "switch")
MODES = ("softcore", "hardcore")

# Short key -> Traderie's "Game version" property value.
GAME_VERSIONS = {
    "rotw": "reign of the warlock",
    "lod": "lord of destruction",
    "classic": "classic (base game)",
}
VERSION_LABELS = {"rotw": "RotW", "lod": "LoD", "classic": "Classic"}
# diablo2.io's sold entries do not say which version they were traded on.
UNKNOWN_VERSION = "unknown"


@dataclass(frozen=True)
class MarketKey:
    platform: str = "PC"
    mode: str = "softcore"
    ladder: bool = True
    game_version: str = "rotw"

    @property
    def label(self) -> str:
        version = VERSION_LABELS.get(self.game_version, self.game_version)
        ladder = "Ladder" if self.ladder else "Non-Ladder"
        return f"{self.platform} · {self.mode.title()} · {ladder} · {version}"
