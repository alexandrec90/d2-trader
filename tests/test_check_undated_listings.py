"""checks/undated_listings.sql: did the last rates and goods runs store Traderie's listings?"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update

from d2_trader.models import Listing, SourceRun
from d2_trader.services.pricing import store_listings
from d2_trader.services.rune_values import rune_item

QUERY = Path(__file__).resolve().parents[1] / "checks" / "undated_listings.sql"
START = datetime(2027, 1, 2, 12, tzinfo=UTC)


async def measured(session) -> dict[str, int]:
    await session.flush()
    connection = await session.connection()
    rows = await connection.exec_driver_sql(QUERY.read_text(encoding="utf-8"))
    return {name: int(value) for name, value in (line.split(" = ") for line in rows.scalars())}


def run(job: str, status: str = "ok", detail: str | None = None, at: datetime = START):
    return SourceRun(job=job, status=status, detail=detail, started_at=at, finished_at=at)


async def stored_at(session, make_listing, *times: datetime) -> None:
    ber = await rune_item(session, "ber")
    for number, at in enumerate(times):
        name = f"seen-{number}"
        await store_listings(session, ber.id, [make_listing(name, 20.0)], at)
        await session.execute(
            update(Listing).where(Listing.external_id == name).values(last_seen_at=at)
        )


async def test_runs_from_before_the_fix_say_nothing(session):
    before = datetime(2026, 12, 26, 3, 17, tzinfo=UTC)
    session.add_all([run(job, "error", "'updated_at'", before) for job in ("rates", "goods")])
    assert set((await measured(session)).values()) == {0}


async def test_both_failures_over_updated_at_count(session):
    session.add(run("rates", "error", "'updated_at'"))
    session.add(run("goods", "error", "50 of 50 listings have no updated_at; their fields are id"))
    found = await measured(session)
    assert found["jobs_ended_by_undated_listings"] == 2
    assert found["jobs_storing_listings"] == 0


async def test_a_later_good_run_clears_a_failed_one(session, make_listing):
    later = START + timedelta(hours=1)
    session.add_all([run("rates", "error", "'updated_at'"), run("rates", at=later)])
    session.add(run("goods"))
    await stored_at(session, make_listing, START, later)
    assert await measured(session) == {
        "jobs_storing_listings": 2,
        "jobs_ended_by_undated_listings": 0,
        "jobs_storing_nothing": 0,
        "listings_stored": 2,
    }


async def test_a_run_that_stored_nothing_is_told_apart_from_an_outage(session):
    session.add_all([run("rates"), run("goods", "blocked", "403")])
    found = await measured(session)
    assert found["jobs_storing_nothing"] == 1
    assert found["jobs_ended_by_undated_listings"] == 0
