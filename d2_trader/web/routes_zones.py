"""The Terror zones page: every terror zone, and which of them send a notification."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.services.zone_watch import (
    UnknownZone,
    read_picks,
    save_watched_zones,
    watched_zones,
)
from d2_trader.terror_zones import ZONES, by_act
from d2_trader.web.pages import get_session, render

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]
PAGE = "/terror-zones"
# Each ticked box posts its zone's key under this name.
FIELD = "zone"


def back(*, message: str | None = None, error: str | None = None) -> RedirectResponse:
    url = PAGE
    if error:
        url += f"?error={quote(error)}"
    elif message:
        url += f"?message={quote(message)}"
    return RedirectResponse(url, status_code=303)


@router.get(PAGE, response_class=HTMLResponse)
async def zones_page(request: Request, session: Db):
    settings = request.app.state.settings
    return await render(
        request,
        session,
        "terror_zones.html",
        acts=by_act(),
        total=len(ZONES),
        watched=await watched_zones(session),
        enabled=settings.terror_zones_enabled,
        poll_minutes=settings.terror_zone_poll_minutes,
    )


@router.post(PAGE)
async def save_zones(request: Request, session: Db):
    """Replace the picked zones with the boxes ticked; none ticked watches none."""
    form = await request.form()
    keys = [v for v in form.getlist(FIELD) if isinstance(v, str)]
    try:
        picked = read_picks(keys)
    except UnknownZone as problem:
        return back(error=f"Nothing saved: {problem}")
    await save_watched_zones(session, picked)
    await session.commit()
    count = len(picked)
    return back(message=f"Watching {count} terror zone{'' if count == 1 else 's'}")
