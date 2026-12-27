"""checks/own_offers.py: would the owner's own offers be deals, and are they left out?"""

import importlib.util
import io
import json
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from d2_trader import config, db
from d2_trader.currency import SEED_RATES
from d2_trader.models import Notification, utcnow
from d2_trader.services.pricing import store_listings
from d2_trader.services.rune_values import rune_item

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "own_offers.py"
spec = importlib.util.spec_from_file_location("own_offers", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = datetime(2026, 12, 27, 15, tzinfo=UTC)
QUIET = {"own": [], "open": 0, "deals": [], "keys": [], "hours": 0.5}


def assigned(tmp_path, text: str) -> Path:
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "collectors.machine.json").write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("told", "on"),
    [('{"d2-trader": "run"}', 1), ('{"d2-trader": "stop"}', 0), ('{"ibkr_trader": "run"}', 0)],
)
def test_the_switch_is_the_dashboards_assignment(tmp_path, monkeypatch, capsys, told, on):
    monkeypatch.setenv("DEVKIT_DIR", str(assigned(tmp_path, told)))
    assert check.main(["x", "switch"]) == 0
    assert capsys.readouterr().out == f"on = {on}\n"


def test_an_assignment_that_cannot_be_read_is_never_off(tmp_path):
    with pytest.raises(OSError):
        check.switched_on(tmp_path)
    with pytest.raises(ValueError):
        check.switched_on(assigned(tmp_path, "{"))


def test_a_worker_is_stalled_only_once_it_had_time_to_store_a_listing():
    assert not check.stalled(1.0, None)
    assert check.stalled(90.0, None), "down while the owner has it on"
    assert not check.stalled(90.0, 0.2), "just switched on"
    assert check.stalled(90.0, 5.0) and check.stalled(None, 5.0)


def test_worker_hours_reads_dockers_state():
    state = {"Running": True, "StartedAt": "2026-12-27T13:00:00.366274496Z"}
    assert check.worker_hours(state, NOW) == pytest.approx(2, abs=0.01)
    assert check.worker_hours({**state, "Running": False}, NOW) is None


def test_the_numbers_count_the_owners_offers_only():
    page = '<a href="/listings/7/open">Ber</a> <a href="/listings/70/open">Lo</a>'
    keys = ["rune-deal:7:ber:20261227T1000", "watch-deal:70:20261227T1000"]
    found = check.numbers(page, {**QUIET, "own": [7, 8], "deals": [7], "keys": keys}, 5.0)
    assert found["own_deal_offers"] == 1
    assert found["own_offers_on_market_page"] == 1
    assert found["own_offers_notified"] == 1
    assert found["collector_stalled"] == 0


def test_an_unknown_command_is_refused(capsys):
    assert check.main(["x", "measure", " "]) == 2
    assert "usage" in capsys.readouterr().err


async def test_the_probe_finds_an_own_offer_the_page_would_list(
    sessions, session, settings, make_listing, monkeypatch
):
    """The probe runs in the app's container, so nothing else would notice a renamed import."""
    now = utcnow()
    ber = await rune_item(session, "ber")
    fair = SEED_RATES["ber"]
    prices = {"mine-deal": fair * 0.8, "mine-fair": fair * 1.5, "theirs": fair * 0.8}
    asks = [
        make_listing(
            name,
            value,
            kind="ask",
            observed_at=now,
            attrs={"poster": "Larzuk001" if name == "theirs" else "RakaniShoes"},
        )
        for name, value in prices.items()
    ]
    await store_listings(session, ber.id, asks, now)
    session.add(
        Notification(
            kind="rune_deal", dedupe_key="rune-deal:7:ber:x", title="", body="", created_at=now
        )
    )
    await session.commit()

    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "make_engine", lambda _url: None)
    monkeypatch.setattr(db, "make_sessions", lambda _engine: sessions)
    source, _, last = check.PROBE.rstrip().rpartition("\n")
    assert last.startswith("asyncio.run(")
    names: dict = {}
    exec(compile(source, "PROBE", "exec"), names)  # noqa: S102 - this repository's own code
    printed = io.StringIO()
    with redirect_stdout(printed):
        await names["main"]("rakanishoes", 3.0)
    found = json.loads(printed.getvalue())
    assert (found["open"], len(found["own"]), len(found["deals"])) == (2, 2, 1)
    assert found["deals"][0] in found["own"]
    assert found["keys"] == ["rune-deal:7:ber:x"]
    assert found["hours"] < timedelta(minutes=5).total_seconds() / 3600
    assert "d2_trader" in sys.modules
