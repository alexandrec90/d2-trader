"""Each market's fitted rune and goods values, kept so the Market page need not refit them.

Fitting a market late in a season reads thousands of trades and takes seconds to half a
minute of CPU. The rates job fits every measured market hourly anyway
(`collector.refresh_rates`), so it stores what it fitted here and the page reads that.

A snapshot is a cache of `listings`, never a second source. It is read only while the
season inputs it was fitted from, the floor and the reset days, are still the current
ones, so a corrected season date is never drawn against the old boundary and a ladder
price never crosses one. Otherwise, and for a market the job does not measure, the page
fits for itself as it always did. Between runs it lags the newest trades by up to the
rates job's interval, the same lag as the derived rates it stores alongside.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.goods import GoodsFit
from d2_trader.markets import MarketKey
from d2_trader.models import Market, ValueSnapshot, utcnow
from d2_trader.rune_model import RuneFit
from d2_trader.seasons import Season, reset_days
from d2_trader.services.goods_values import fit_market_goods
from d2_trader.services.rune_values import fit_market, model_floor
from d2_trader.trend import PathPoint

Observed = Mapping[str, Sequence[tuple[date, float]]]


def fit_inputs(seasons: list[Season], ladder: bool, now: datetime) -> tuple[date, list[str]]:
    """The season inputs a market's fit depends on: its floor, and its reset days in order."""
    floor = model_floor(seasons, ladder, now).date()
    return floor, sorted(day.isoformat() for day in reset_days(seasons, ladder))


def paths_to_json(paths: Mapping[str, Sequence[PathPoint]]) -> dict[str, list[list]]:
    return {
        key: [[p.day.isoformat(), p.value, p.low, p.high, p.observations] for p in path]
        for key, path in paths.items()
    }


def paths_from_json(data: Mapping[str, list[list]]) -> dict[str, list[PathPoint]]:
    return {
        key: [
            PathPoint(date.fromisoformat(day), value, low, high, observations)
            for day, value, low, high, observations in rows
        ]
        for key, rows in data.items()
    }


def observed_to_json(observed: Observed) -> dict[str, list[list]]:
    return {
        key: [[day.isoformat(), value] for day, value in rows] for key, rows in observed.items()
    }


def observed_from_json(data: Mapping[str, list[list]]) -> dict[str, list[tuple[date, float]]]:
    return {
        key: [(date.fromisoformat(day), value) for day, value in rows] for key, rows in data.items()
    }


def rune_fit_to_json(fit: RuneFit) -> dict:
    return {
        "paths": paths_to_json(fit.paths),
        "direct": dict(fit.direct),
        "trades": fit.trades,
        "observed": observed_to_json(fit.observed),
    }


def rune_fit_from_json(data: Mapping) -> RuneFit:
    return RuneFit(
        paths_from_json(data["paths"]),
        dict(data["direct"]),
        data["trades"],
        observed_from_json(data["observed"]),
    )


def goods_fit_to_json(fit: GoodsFit) -> dict:
    return {
        "paths": paths_to_json(fit.paths),
        "observed": observed_to_json(fit.observed),
        "direct": dict(fit.direct),
    }


def goods_fit_from_json(data: Mapping) -> GoodsFit:
    return GoodsFit(
        paths_from_json(data["paths"]),
        observed_from_json(data["observed"]),
        dict(data["direct"]),
    )


async def save_snapshot(
    session: AsyncSession,
    market_id: int,
    ladder: bool,
    seasons: list[Season],
    now: datetime,
    fits: tuple[RuneFit, GoodsFit],
) -> None:
    """Keep a market's fits, the pair `load_snapshot` returns, replacing the ones before."""
    fit, goods = fits
    floor, breaks = fit_inputs(seasons, ladder, now)
    values = {
        "floor": floor,
        "breaks": breaks,
        "runes": rune_fit_to_json(fit),
        "goods": goods_fit_to_json(goods),
        "fitted_at": utcnow(),
    }
    statement = insert(ValueSnapshot).values(market_id=market_id, **values)
    await session.execute(
        statement.on_conflict_do_update(index_elements=[ValueSnapshot.market_id], set_=values)
    )


async def load_snapshot(
    session: AsyncSession, market: MarketKey, seasons: list[Season], now: datetime
) -> tuple[RuneFit, GoodsFit] | None:
    """A market's kept fits, or None when there are none or the season inputs have moved."""
    query = (
        select(ValueSnapshot)
        .join(Market, Market.id == ValueSnapshot.market_id)
        .where(
            Market.platform == market.platform,
            Market.mode == market.mode,
            Market.ladder == market.ladder,
            Market.game_version == market.game_version,
        )
    )
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None or (row.floor, row.breaks) != fit_inputs(seasons, market.ladder, now):
        return None
    return rune_fit_from_json(row.runes), goods_fit_from_json(row.goods)


async def market_values(
    session: AsyncSession, market: MarketKey, seasons: list[Season], now: datetime
) -> tuple[RuneFit, GoodsFit]:
    """A market's rune and goods values: kept ones when they still hold, else fitted now."""
    kept = await load_snapshot(session, market, seasons, now)
    if kept is not None:
        return kept
    fit = await fit_market(session, market, seasons, now)
    return fit, await fit_market_goods(session, market, fit, seasons, now)
