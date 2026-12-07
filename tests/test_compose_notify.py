"""The containers that send alerts see the PC's devkit topic.

`devkit_notify` reads `DEVKIT_NTFY_TOPIC` from the process environment, and in a Linux
container that is the only place it can come from: the registry fallback is Windows-only.
If compose stopped passing it through, every alert would quietly stay in the Inbox.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def app_image_block() -> str:
    """The shared `x-app-image` anchor, up to the `services:` key."""
    return COMPOSE.split("x-app-image: &app-image", 1)[1].split("\nservices:", 1)[0]


def test_the_shared_image_passes_the_machines_topic_through():
    block = app_image_block()
    assert "DEVKIT_NTFY_TOPIC: ${DEVKIT_NTFY_TOPIC:-}" in block
    assert "DEVKIT_NTFY_SERVER: ${DEVKIT_NTFY_SERVER:-}" in block


def test_app_and_worker_are_built_from_the_shared_image():
    for name in ("app", "worker"):
        service = re.search(rf"\n  {name}:\n((?:    .*\n|\n)*)", COMPOSE)
        assert service, name
        assert "<<: *app-image" in service.group(1), name


def test_the_topic_is_never_an_app_setting():
    # The topic is the only secret on a public server; it lives on the PC, not in a repo.
    assert "DEVKIT_NTFY_TOPIC" not in (ROOT / ".env.example").read_text(encoding="utf-8")
