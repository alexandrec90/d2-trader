"""Everything around the watchlists: inbox, calendar, rate pins, source health."""

import os
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.currency import normalize_currency
from d2_trader.release import RELEASE_ENV
from d2_trader.models import utcnow
from d2_trader.seasons import typical_season_days
from d2_trader.services.calendar import apply_date, current_state
from d2_trader.services.live import data_version
from d2_trader.services.notify import mark_all_read, recent_notifications, unread_count
from d2_trader.services.rates import clear_manual_rate, load_rates, rate_rows, set_manual_rate
from d2_trader.services.sources_view import source_health
from d2_trader.web.pages import get_session, render
from d2_trader.web.routes_watch import HIDDEN_CURRENCIES, redirect

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]


@router.get("/notifications", response_class=HTMLResponse)
async def notifications(request: Request, session: Db):
    return await render(
        request, session, "notifications.html", items=await recent_notifications(session)
    )


@router.post("/notifications/read")
async def read_notifications(session: Db):
    await mark_all_read(session)
    await session.commit()
    return redirect("/notifications")


@router.get("/api/live")
async def live(session: Db) -> dict:
    """What an open page polls: whether to redraw, and what to tell the operator."""
    latest = await recent_notifications(session, 1)
    newest = latest[0] if latest and latest[0].read_at is None else None
    return {
        "version": await data_version(session),
        "count": await unread_count(session),
        "latest": {"id": newest.id, "title": newest.title, "body": newest.body} if newest else None,
    }


@router.get("/api/release")
async def served_release() -> dict:
    """The release this process started on, which `python -m d2_trader.release wait` reads."""
    return {"release": os.environ.get(RELEASE_ENV, "")}


@router.get("/seasons", response_class=HTMLResponse)
async def seasons_page(request: Request, session: Db):
    now = utcnow()
    state, seasons = await current_state(session, now)
    return await render(
        request,
        session,
        "seasons.html",
        state=state,
        seasons=sorted(seasons, key=lambda s: -s.number),
        typical_days=typical_season_days(seasons),
    )


def parse_moment(value: str) -> datetime | None:
    """A `datetime-local` value, read as UTC, as the form says."""
    return datetime.fromisoformat(value).replace(tzinfo=UTC) if value else None


@router.post("/seasons")
async def save_season(
    session: Db,
    number: Annotated[int, Form(gt=0)],
    starts_at: Annotated[str, Form()] = "",
    ends_at: Annotated[str, Form()] = "",
):
    """A manual date outranks every source, so a bad parse can always be overruled."""
    start, end = parse_moment(starts_at), parse_moment(ends_at)
    if start:
        await apply_date(session, number, "start", start, "manual")
    if end:
        await apply_date(session, number, "end", end, "manual")
    await session.commit()
    return redirect("/seasons", message=f"Season {number} updated")


async def rates_context(session: AsyncSession) -> dict[str, object]:
    """What the Market page's rates section shows: every rate, and who set it."""
    rows = [r for r in await rate_rows(session) if r.currency not in HIDDEN_CURRENCIES]
    rates = await load_rates(session, None)
    return {
        "rates": {c: v for c, v in rates.items() if c not in HIDDEN_CURRENCIES},
        "manual": {r.currency for r in rows if r.source == "manual"},
        "derived": [r for r in rows if r.source == "derived"],
    }


# The rates live on the Market page, in its own section.
RATES_PAGE = "/market"


@router.post("/rates")
async def save_rate(
    session: Db,
    currency: Annotated[str, Form()],
    value_ist: Annotated[float, Form(gt=0)],
):
    key = normalize_currency(currency)
    if key == "ist":
        return redirect(RATES_PAGE, error="Ist is the unit, so it is always 1")
    await set_manual_rate(session, key, value_ist)
    await session.commit()
    return redirect(RATES_PAGE, message=f"{key.title()} set to {value_ist:g} Ist")


@router.post("/rates/{currency}/clear")
async def clear_rate(currency: str, session: Db):
    await clear_manual_rate(session, currency)
    await session.commit()
    return redirect(RATES_PAGE)


@router.get("/sources", response_class=HTMLResponse)
async def sources_page(request: Request, session: Db):
    return await render(
        request,
        session,
        "sources.html",
        health=await source_health(session, request.app.state.settings),
    )
