"""The dashboard over real HTTP: what a browser loads, and how fast while a collector writes.

`.claude/rules/dashboards.md`: a dashboard request hands over what the worker already
wrote, never computes. Here the worker is the collector, which holds a write transaction
on `listings` and the tables beside it for as long as a pass takes. `collector_mid_write`
stands in for one: a second connection holding the same lock, so a request that waited
on the collector, or did its work, would show up as one over the budget.

The server is uvicorn on a socket of its own, on the test's event loop and the test's
rolled-back transaction, so these run in the default suite like any database test.
"""

import asyncio
import importlib.util
import socket
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn
from sqlalchemy import text

from d2_trader.db import make_engine
from d2_trader.web.app import create_app

ROOT = Path(__file__).resolve().parent.parent
# Loaded by path, as `test_e2e.py` loads `scripts/e2e.py`: `scripts/hooks` is no package.
# It imports `harness_config` beside it, so that directory goes on the path first.
sys.path.insert(0, str(ROOT / "scripts" / "hooks"))
SPEC = importlib.util.spec_from_file_location(
    "dashboard_tests", ROOT / "scripts" / "hooks" / "dashboard_tests.py"
)
assert SPEC is not None
assert SPEC.loader is not None
dashboard_tests = importlib.util.module_from_spec(SPEC)
# Its `@dataclass` looks the module up in `sys.modules` while the body runs.
sys.modules["dashboard_tests"] = dashboard_tests
SPEC.loader.exec_module(dashboard_tests)

# Every tab, then what each page load fetches besides itself.
PAGES = ["/", "/seasons", "/market", "/holdings", "/sources", "/notifications"]
FETCHED = ["/static/app.css", "/static/app.js", "/static/favicon.svg", "/api/live"]
# The tables a collector pass writes, and so holds for the length of one.
COLLECTOR_TABLES = "listings, source_runs, value_snapshots, currency_rates"
STARTUP_TIMEOUT_S = 10


async def _until_started(server: uvicorn.Server, task: asyncio.Task) -> None:
    while not server.started:
        if task.done():
            await task  # Raises whatever stopped it from starting.
            raise RuntimeError("uvicorn exited before it started")
        await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def served(sessions, settings) -> AsyncIterator[str]:
    """The dashboard's base URL, served by uvicorn on a free local port."""
    app = create_app(sessions, settings)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="on", log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        await asyncio.wait_for(_until_started(server, task), STARTUP_TIMEOUT_S)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        listener.close()


@pytest_asyncio.fixture
async def collector_mid_write(database_url) -> AsyncIterator[None]:
    """A collector pass in progress: its write lock held on another connection."""
    engine = make_engine(database_url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            await connection.execute(text(f"LOCK TABLE {COLLECTOR_TABLES} IN ROW EXCLUSIVE MODE"))
            yield
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.dashboard_e2e
async def test_every_tab_serves_over_http_before_any_collector_has_run(served):
    async with httpx.AsyncClient(base_url=served, trust_env=False) as http:
        for path in PAGES:
            page = await http.get(path)
            assert page.status_code == 200, path
            assert '<nav aria-label="Main">' in page.text, path
        for path in FETCHED:
            assert (await http.get(path)).status_code == 200, path


@pytest.mark.dashboard_e2e
async def test_an_open_page_polls_and_redraws_over_http(served):
    """What `app.js` fetches after the load: `/api/live`, then the page again with
    `X-Live`, whose `<main>` it swaps in."""
    async with httpx.AsyncClient(base_url=served, trust_env=False) as http:
        live = (await http.get("/api/live")).json()
        assert live["count"] == 0
        assert live["latest"] is None
        assert "version" in live
        redraw = await http.get("/", headers={"X-Live": "1"})
        assert redraw.status_code == 200
        assert "<main>" in redraw.text


@pytest.mark.dashboard_perf
async def test_a_page_load_answers_within_budget_while_a_collector_writes(
    served, collector_mid_write
):
    budget = dashboard_tests.budget_seconds(ROOT)
    slow = []
    for path in PAGES + FETCHED:
        # `too_slow` blocks, and this loop is the one serving, so it times from a thread.
        said = await asyncio.to_thread(dashboard_tests.too_slow, served + path, budget)
        if said:
            slow.append(said)
    assert not slow, "\n".join(slow)
