"""Measure for checks/own-offers-left-out.toml: are the owner's own offers left out?

    own_offers.py switch             # `on = 1` while the owner has the collector on
    own_offers.py measure USERNAME   # USERNAME is the owner's name on Traderie

`switch` reads what the Collectors table of devkit's dashboard sets: "runs on" this PC, or
"off". It is read from the assignment, not from the container, so a collector that crashed
while it should run is still on, and its check still measured. An assignment that cannot be
read is an error, never "off".

`measure` changes nothing and prints:

- `own_deal_offers`: the owner's open offers, asks and bids, that the Market page would list
  as deals were they someone else's. Asked of the page's own code with its username filter
  off, so an offer at an ordinary price, which no page lists for anyone, does not count;
- `own_open_offers`: every offer of the owner's seen in the last `FRESH_HOURS`;
- `own_offers_on_market_page`: the owner's offers the page really links to;
- `own_offers_notified`: rune and watch deal notifications sent for one of them;
- `collector_stalled`: 1 when no Traderie listing was stored for `FRESH_HOURS` although the
  worker has had that long, so that the zeros above say nothing;
- `hours_since_a_listing`: how long ago one was.

Stdlib only: devkit's `acceptance.py` runs it with the machine's Python. `PROBE` runs in the
app's container.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

PROJECT = "d2-trader"
APP, WORKER = "d2-trader-app-1", "d2-trader-worker-1"
PAGE = "http://127.0.0.1:8010/market?all=1"
# Runes are collected hourly; three hours is two missed runs.
FRESH_HOURS = 3.0

PROBE = """
import asyncio, json, sys
from datetime import timedelta
from sqlalchemy import func, select
from d2_trader.config import get_settings
from d2_trader.db import make_engine, make_sessions
from d2_trader.markets import MarketKey
from d2_trader.models import Listing, Notification, utcnow
from d2_trader.web.routes_market import PageAsk, offers_context

async def main(owner, fresh_hours):
    settings, now = get_settings(), utcnow()
    unfiltered = settings.model_copy(update={"traderie_username": ""})
    async with make_sessions(make_engine(settings.database_url))() as session:
        mine = func.lower(Listing.attrs["poster"].as_string()) == owner
        own = dict((await session.execute(
            select(Listing.id, Listing.last_seen_at).where(Listing.source == "traderie", mine)
        )).all())
        newest = (await session.execute(
            select(func.max(Listing.last_seen_at)).where(Listing.source == "traderie")
        )).scalar()
        page = await offers_context(session, MarketKey(), unfiltered, PageAsk(show_all=True), now)
        keys = (await session.execute(select(Notification.dedupe_key))).scalars().all()
    since = now - timedelta(hours=fresh_hours)
    print(json.dumps({
        "own": sorted(own),
        "open": sum(seen >= since for seen in own.values()),
        "deals": sorted({d.listing.id for d in page["discounts"]} & set(own)),
        "keys": [k for k in keys if k and k.split(":")[0] in ("rune-deal", "watch-deal")],
        "hours": (now - newest).total_seconds() / 3600 if newest else None,
    }))

asyncio.run(main(sys.argv[1].casefold(), float(sys.argv[2])))
"""


def switched_on(devkit: Path) -> bool:
    """Whether the owner has this PC running the collector. No entry is the page's "off"."""
    told = json.loads((devkit / "logs" / "collectors.machine.json").read_text(encoding="utf-8"))
    return told.get(PROJECT) == "run"


def worker_hours(state: dict, now: datetime) -> float | None:
    """How long the worker has been up; None when it is not."""
    if not state.get("Running"):
        return None
    # Docker prints nanoseconds, which `fromisoformat` cuts to microseconds.
    return (now - datetime.fromisoformat(state["StartedAt"])).total_seconds() / 3600


def stalled(listing_hours: float | None, up_hours: float | None) -> bool:
    """No fresh listing, from a worker that is down or has been up long enough to store one."""
    if listing_hours is not None and listing_hours <= FRESH_HOURS:
        return False
    return up_hours is None or up_hours > FRESH_HOURS


def numbers(page: str, probed: dict, up_hours: float | None) -> dict[str, float]:
    own = {str(n) for n in probed["own"]}
    linked = set(re.findall(r"/listings/(\d+)/open", page))
    hours = probed["hours"]
    return {
        "own_deal_offers": len(probed["deals"]),
        "own_open_offers": probed["open"],
        "own_offers_on_market_page": len(own & linked),
        "own_offers_notified": sum(key.split(":")[1] in own for key in probed["keys"]),
        "collector_stalled": int(stalled(hours, up_hours)),
        "hours_since_a_listing": -1 if hours is None else round(hours, 1),
    }


def docker(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, text=True, encoding="utf-8"
    )
    if done.returncode:
        sys.exit(f"docker {args[0]} exited {done.returncode}: {done.stderr.strip()[-600:]}")
    return done.stdout


def measure(owner: str) -> dict[str, float]:
    # The page first: devkit's gateway starts the app's container on the first request.
    with urllib.request.urlopen(PAGE, timeout=300) as reply:
        page = reply.read().decode()
    said = docker("exec", "-i", APP, "python", "-", owner, str(FRESH_HOURS), stdin=PROBE)
    state = json.loads(docker("inspect", WORKER, "--format", "{{json .State}}"))
    return numbers(page, json.loads(said), worker_hours(state, datetime.now(UTC)))


def main(argv: list[str]) -> int:
    if argv[1:] == ["switch"]:
        print(f"on = {int(switched_on(Path(os.environ['DEVKIT_DIR'])))}")
        return 0
    if len(argv) != 3 or argv[1] != "measure" or not argv[2].strip():
        print("usage: own_offers.py switch | measure USERNAME", file=sys.stderr)
        return 2
    for name, value in measure(argv[2]).items():
        print(f"{name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
