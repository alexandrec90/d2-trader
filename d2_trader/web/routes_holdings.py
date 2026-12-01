"""Holdings: what the operator holds in each market, which the Market page's discounts
are filtered by."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader.markets import MarketKey
from d2_trader.services.holdings import (
    BadHolding,
    holding_groups,
    load_holdings,
    read_quantities,
    save_holdings,
)
from d2_trader.services.rune_values import HIGH_FROM, measured_markets
from d2_trader.web.pages import get_session, render
from d2_trader.web.routes_market import PageMarket, market_query, page_market

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]
PAGE = "/holdings"


def form_market(fields: dict[str, str]) -> MarketKey:
    """The market a holdings form was for, read as `page_market` reads a query."""
    return page_market(
        fields.get("platform", "PC"),
        fields.get("mode", "softcore"),
        fields.get("ladder", "true").lower() in ("true", "1", "yes", "on"),
        fields.get("version", "rotw"),
    )


def back_to(market: MarketKey, *, message: str | None = None, error: str | None = None):
    url = f"{PAGE}?{market_query(market)}"
    if error:
        url += f"&error={quote(error)}"
    elif message:
        url += f"&message={quote(message)}"
    return RedirectResponse(url, status_code=303)


@router.get(PAGE, response_class=HTMLResponse)
async def holdings_page(request: Request, session: Db, market: PageMarket):
    held = await load_holdings(session, market)
    return await render(
        request,
        session,
        "holdings.html",
        market=market,
        query=market_query(market),
        markets=[(m, market_query(m)) for m in await measured_markets(session)],
        groups=holding_groups(held),
        held=held,
        high_from=HIGH_FROM.title(),
    )


@router.post(PAGE)
async def save_holdings_form(request: Request, session: Db):
    """Replace one market's saved holdings with the form's counts."""
    form = await request.form()
    fields = [(k, v) for k, v in form.multi_items() if isinstance(v, str)]
    market = form_market(dict(fields))
    try:
        held = read_quantities(fields)
    except BadHolding as problem:
        return back_to(market, error=f"Nothing saved: {problem}")
    await save_holdings(session, market, held)
    await session.commit()
    return back_to(market, message="Holdings saved")
