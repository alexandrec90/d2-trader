"""Kept rune and goods fits, on real Postgres."""

from dataclasses import replace
from datetime import date, timedelta

from conftest import NOW, S15, S16
from sqlalchemy import func, select

from d2_trader.goods import GoodsFit
from d2_trader.markets import MarketKey
from d2_trader.models import ValueSnapshot
from d2_trader.rune_model import RuneFit
from d2_trader.services.catalog import get_or_create_market
from d2_trader.services.snapshots import (
    fit_inputs,
    goods_fit_from_json,
    goods_fit_to_json,
    load_snapshot,
    market_values,
    observed_from_json,
    observed_to_json,
    paths_from_json,
    paths_to_json,
    rune_fit_from_json,
    rune_fit_to_json,
    save_snapshot,
)
from d2_trader.trend import PathPoint

SEASONS = [S15, S16]
DAY = NOW.date()
DEEP = "deep worldstone shard"


def path(value: float) -> list[PathPoint]:
    return [
        PathPoint(DAY - timedelta(days=1), value * 0.9, value * 0.8, value, 0),
        PathPoint(DAY, value, value * 0.9, value * 1.1, 3),
    ]


RUNES = RuneFit(
    {"ist": path(1.0), "jah": path(40.0)},
    {"ist": 3, "jah": 3},
    3,
    {"jah": [(DAY, 41.5), (DAY, 38.25)]},
)
GOODS = GoodsFit({DEEP: path(0.05)}, {DEEP: [(DAY, 0.05)]}, {DEEP: 1})


def test_a_rune_fit_survives_the_round_trip():
    assert rune_fit_from_json(rune_fit_to_json(RUNES)) == RUNES


def test_a_goods_fit_survives_the_round_trip():
    assert goods_fit_from_json(goods_fit_to_json(GOODS)) == GOODS


def test_paths_are_kept_as_plain_rows_and_read_back():
    paths = {"jah": path(40.0)}
    data = paths_to_json(paths)
    assert data["jah"][1] == [DAY.isoformat(), 40.0, 40.0 * 0.9, 40.0 * 1.1, 3]
    assert paths_from_json(data) == paths
    assert paths_from_json(paths_to_json({})) == {}


def test_observed_trades_are_kept_as_plain_rows_and_read_back():
    observed = {"jah": [(DAY, 41.5), (DAY, 38.25)], "ist": []}
    data = observed_to_json(observed)
    assert data == {"jah": [[DAY.isoformat(), 41.5], [DAY.isoformat(), 38.25]], "ist": []}
    assert observed_from_json(data) == observed


def test_empty_fits_survive_the_round_trip():
    empty = RuneFit({}, {}, 0)
    assert rune_fit_from_json(rune_fit_to_json(empty)) == empty
    assert goods_fit_from_json(goods_fit_to_json(GoodsFit())) == GoodsFit()


def test_a_ladder_fit_reads_from_its_season_and_breaks_at_each_start():
    floor, breaks = fit_inputs(SEASONS, True, NOW)
    assert floor == S15.starts_at.date()
    assert breaks == [S15.starts_at.date().isoformat(), S16.starts_at.date().isoformat()]


def test_a_non_ladder_fit_breaks_at_each_transfer():
    _, breaks = fit_inputs(SEASONS, False, NOW)
    assert breaks == [S15.ends_at.date().isoformat()]


async def keep(session, market=None, seasons=SEASONS, runes=RUNES):
    market = market or MarketKey()
    row = await get_or_create_market(session, market)
    await save_snapshot(session, row.id, market.ladder, seasons, NOW, (runes, GOODS))


async def test_kept_fits_are_read_instead_of_fitting(session):
    """No trades are stored, so a fit made now would value nothing."""
    await keep(session)
    runes, goods = await market_values(session, MarketKey(), SEASONS, NOW)
    assert runes == RUNES
    assert goods == GOODS


async def test_without_kept_fits_the_market_is_fitted_now(session):
    runes, goods = await market_values(session, MarketKey(), SEASONS, NOW)
    assert (runes.trades, runes.paths, goods.paths) == (0, {}, {})


async def test_a_moved_season_date_retires_the_kept_fits(session):
    """A ladder price never crosses a season boundary, the corrected one included."""
    await keep(session)
    moved = [replace(S15, starts_at=S15.starts_at - timedelta(days=1)), S16]
    assert await load_snapshot(session, MarketKey(), moved, NOW) is None
    runes, _ = await market_values(session, MarketKey(), moved, NOW)
    assert runes.trades == 0


async def test_a_new_reset_retires_the_kept_fits(session):
    await keep(session, seasons=[S15])
    assert await load_snapshot(session, MarketKey(), SEASONS, NOW) is None


async def test_kept_fits_belong_to_their_own_market(session):
    await keep(session)
    assert await load_snapshot(session, MarketKey(mode="hardcore"), SEASONS, NOW) is None


async def test_keeping_again_replaces_the_last_fits(session):
    await keep(session)
    later = replace(RUNES, trades=7)
    await keep(session, runes=later)
    assert await session.scalar(select(func.count(ValueSnapshot.id))) == 1
    runes, _ = await load_snapshot(session, MarketKey(), SEASONS, NOW)
    assert runes.trades == 7


async def test_a_kept_fit_keeps_its_days_as_dates(session):
    await keep(session)
    runes, goods = await load_snapshot(session, MarketKey(), SEASONS, NOW)
    assert isinstance(runes.paths["jah"][-1].day, date)
    assert goods.observed[DEEP] == [(DAY, 0.05)]
