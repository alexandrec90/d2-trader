"""The price history chart, drawn on the server as SVG.

One axis, in Ist. Asks are a band with a median line, sales are a line with markers, and
season boundaries are always visible, because a price comparison across a reset is
meaningless and the chart has to say so. Hover detail is in `static/app.js`.
"""

import json
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape

from markupsafe import Markup

from d2_trader.currency import format_like, format_range, format_value
from d2_trader.seasons import Season
from d2_trader.stats import DayPoint
from d2_trader.trend import PathPoint

WIDTH, HEIGHT = 860, 300
LEFT, RIGHT, TOP, BOTTOM = 52, 20, 26, 28
MIN_POINTS = 2
# Connecting two days further apart than this would draw data that does not exist.
MAX_GAP_DAYS = 3
TICKS = 4


@dataclass(frozen=True)
class Chart:
    svg: Markup
    data: Markup


def nice_ceiling(value: float) -> float:
    """The next round number above `value`, so axis labels read cleanly."""
    if value <= 0:
        return 1.0
    magnitude = 10.0 ** (len(str(int(value))) - 1) if value >= 1 else 0.1
    while magnitude > value:
        magnitude /= 10
    for step in (1, 2, 2.5, 4, 6, 8, 10):
        if step * magnitude >= value:
            return step * magnitude
    return 10 * magnitude


class Scale:
    def __init__(self, start: date, end: date, ceiling: float) -> None:
        self.start = start
        self.days = max((end - start).days, 1)
        self.ceiling = ceiling

    def x(self, day: date) -> float:
        span = WIDTH - LEFT - RIGHT
        return round(LEFT + (day - self.start).days / self.days * span, 1)

    def y(self, value: float) -> float:
        span = HEIGHT - TOP - BOTTOM
        return round(TOP + (1 - value / self.ceiling) * span, 1)


def split_runs(days: list[DayPoint]) -> list[list[DayPoint]]:
    """Consecutive stretches of points, so a line breaks where the data does."""
    runs: list[list[DayPoint]] = []
    for point in days:
        if runs and (point.day - runs[-1][-1].day).days <= MAX_GAP_DAYS:
            runs[-1].append(point)
        else:
            runs.append([point])
    return runs


def _polyline(points: list[tuple[float, float]]) -> str:
    return " ".join(f"{x},{y}" for x, y in points)


def _trace(run: list[DayPoint], field: str, scale: Scale) -> list[tuple[float, float]]:
    """A run's points along one field. Runs are filtered, so each has a value."""
    return [(scale.x(p.day), scale.y(getattr(p, field))) for p in run]


def _asks(days: list[DayPoint], scale: Scale) -> list[str]:
    marks = []
    for run in split_runs([p for p in days if p.ask_median is not None]):
        line = _trace(run, "ask_median", scale)
        marks.append(f'<polyline class="line ask" points="{_polyline(line)}"/>')
    return marks


def _sales(days: list[DayPoint], scale: Scale) -> list[str]:
    """Each day's median sale as a dot. The line through them is the model's, below."""
    points = [p for p in days if p.sold_median is not None]
    return [
        f'<circle class="dot sold" cx="{x}" cy="{y}" r="4"/>'
        for x, y in _trace(points, "sold_median", scale)
    ]


def _estimate(path: list[PathPoint], scale: Scale) -> list[str]:
    """The modelled price and its 95% band, drawn through quiet days too."""
    if len(path) < MIN_POINTS:
        return []
    top = [(scale.x(p.day), scale.y(min(p.high, scale.ceiling))) for p in path]
    bottom = [(scale.x(p.day), scale.y(p.low)) for p in reversed(path)]
    line = [(scale.x(p.day), scale.y(p.value)) for p in path]
    return [
        f'<polygon class="band sold" points="{_polyline(top + bottom)}"/>',
        f'<polyline class="line sold" points="{_polyline(line)}"/>',
    ]


def _grid(scale: Scale) -> list[str]:
    marks = []
    for tick in range(TICKS + 1):
        value = scale.ceiling * tick / TICKS
        y = scale.y(value)
        marks.append(f'<line class="grid" x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y}" y2="{y}"/>')
        marks.append(
            f'<text class="axis" x="{LEFT - 8}" y="{y + 4}" text-anchor="end">{value:g}</text>'
        )
    return marks


def _date_axis(scale: Scale) -> list[str]:
    marks = []
    for tick in range(5):
        day = scale.start + timedelta(days=round(scale.days * tick / 4))
        anchor = ("start", "middle", "middle", "middle", "end")[tick]
        marks.append(
            f'<text class="axis" x="{scale.x(day)}" y="{HEIGHT - 8}" '
            f'text-anchor="{anchor}">{day:%b %d}</text>'
        )
    return marks


def _in_range(day: date, scale: Scale) -> bool:
    return 0 <= (day - scale.start).days <= scale.days


def _seasons(seasons: list[Season], scale: Scale, now: datetime) -> list[str]:
    """Off-season spans shaded, and a labelled rule at every season start."""
    marks = []
    ordered = sorted(seasons, key=lambda s: s.number)
    for index, season in enumerate(ordered):
        following = ordered[index + 1] if index + 1 < len(ordered) else None
        start = season.starts_at.date()
        if _in_range(start, scale):
            x = scale.x(start)
            marks.append(
                f'<line class="reset" x1="{x}" x2="{x}" y1="{TOP}" y2="{HEIGHT - BOTTOM}"/>'
            )
            marks.append(
                f'<text class="reset-label" x="{x + 4}" y="{TOP - 8}">S{season.number}</text>'
            )
        if season.ends_at and season.ends_at <= now:
            gap_end = following.starts_at.date() if following else now.date()
            left = scale.x(max(season.ends_at.date(), scale.start))
            right = scale.x(min(gap_end, scale.start + timedelta(days=scale.days)))
            if right > left:
                marks.append(
                    f'<rect class="gap" x="{left}" y="{TOP}" width="{round(right - left, 1)}" '
                    f'height="{HEIGHT - TOP - BOTTOM}"/>'
                )
    return marks


def _tooltip_rows(
    days: list[DayPoint], path: list[PathPoint], scale: Scale, rates: dict[str, float]
) -> list[dict]:
    modelled = {p.day: p for p in path}
    rows = []
    for p in days:
        lines = [
            f"Median sold: {format_value(p.sold_median, rates)} ({p.sold_count})",
            f"Median ask: {format_value(p.ask_median, rates)}",
            f"Asks: {format_range(p.ask_low, p.ask_high, rates)}",
        ]
        estimate = modelled.get(p.day)
        if estimate:
            band = format_range(estimate.low, estimate.high, rates)
            value = format_like(estimate.value, estimate.high, rates)
            lines.insert(0, f"Estimate: {value} (95%: {band})")
        rows.append({"x": scale.x(p.day), "day": f"{p.day:%b %d, %Y}", "lines": lines})
    return rows


def _finish(marks: list[str], rows: list[dict], title: str) -> Chart:
    svg = (
        f'<svg class="chart" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        f'aria-label="{escape(title, quote=True)}">{"".join(marks)}'
        f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{HEIGHT - BOTTOM}" hidden/>'
        f'<rect class="hit" x="{LEFT}" y="{TOP}" width="{WIDTH - LEFT - RIGHT}" '
        f'height="{HEIGHT - TOP - BOTTOM}"/></svg>'
    )
    payload = json.dumps(rows).replace("<", "\\u003c")
    return Chart(
        Markup(svg),  # noqa: S704 - built here from numbers and an escaped title
        Markup(payload),  # noqa: S704 - JSON with every `<` already escaped
    )


def daily_medians(observed: list[tuple[date, float]]) -> dict[date, tuple[float, int]]:
    """Each day's median implied value, and how many trades it is the median of."""
    by_day: dict[date, list[float]] = {}
    for day, value in observed:
        by_day.setdefault(day, []).append(value)
    return {day: (statistics.median(v), len(v)) for day, v in sorted(by_day.items())}


def _rune_rows(
    path: list[PathPoint], medians: dict[date, tuple[float, int]], scale: Scale, ber: float | None
) -> list[dict]:
    rows = []
    for p in path:
        other = f"{p.value / ber:.3g} Ber" if ber else f"{1 / p.value:.3g} per Ist"
        lines = [
            f"Estimate: {p.value:.3g} Ist ({other})",
            f"95% CI {p.low:.3g} to {p.high:.3g} Ist",
        ]
        if p.day in medians:
            median, count = medians[p.day]
            lines.append(f"Median trade: {median:.3g} Ist ({count} trades)")
        else:
            lines.append("No trades that day: estimated")
        rows.append({"x": scale.x(p.day), "day": f"{p.day:%b %d, %Y}", "lines": lines})
    return rows


def rune_chart(
    path: list[PathPoint],
    observed: list[tuple[date, float]],
    seasons: list[Season],
    *,
    ber: float | None,
    now: datetime,
    title: str,
) -> Chart | None:
    """A rune's (or good's) modelled value in Ist, its 95% band, and each day's median trade.

    The tooltip also gives the value in Ber, or without `ber`, how many an Ist buys.

    A trade's dot is what it implied the rune was worth, with the other side valued at
    the model's estimate. A bait trade's dot can sit far off the scale; it is left out of
    the drawing but not the tooltip, as the band is cut at the top.
    """
    if len(path) < MIN_POINTS:
        return None
    medians = daily_medians(observed)
    peak = max(min(p.high, 2 * p.value) for p in path)
    peak = max([peak, *(m for m, _ in medians.values() if m <= 2 * peak)])
    scale = Scale(path[0].day, max(path[-1].day, now.date()), nice_ceiling(peak))
    dots = [
        f'<circle class="dot sold" cx="{scale.x(day)}" cy="{scale.y(median)}" r="4"/>'
        for day, (median, _) in medians.items()
        if median <= scale.ceiling and _in_range(day, scale)
    ]
    marks = [
        *_seasons(seasons, scale, now),
        *_grid(scale),
        *_date_axis(scale),
        *_estimate(path, scale),
        *dots,
    ]
    return _finish(marks, _rune_rows(path, medians, scale, ber), title)


def price_chart(
    days: list[DayPoint],
    seasons: list[Season],
    rates: dict[str, float],
    *,
    now: datetime,
    title: str,
    path: list[PathPoint] | None = None,
) -> Chart | None:
    """The chart, or None when there are too few days to draw a line through."""
    if len(days) < MIN_POINTS:
        return None
    path = path or []
    highs = [v for p in days for v in (p.ask_median, p.sold_median) if v is not None]
    highs += [min(p.high, 2 * p.value) for p in path]
    start = min(days[0].day, path[0].day) if path else days[0].day
    scale = Scale(start, max(days[-1].day, now.date()), nice_ceiling(max(highs, default=1)))
    marks = [
        *_seasons(seasons, scale, now),
        *_grid(scale),
        *_date_axis(scale),
        *_estimate(path, scale),
        *_asks(days, scale),
        *_sales(days, scale),
    ]
    return _finish(marks, _tooltip_rows(days, path, scale, rates), title)
