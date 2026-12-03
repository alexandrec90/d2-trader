"""Telling the operator. The dashboard inbox always works; the push goes through devkit.

The push is devkit's one sender (`d2_trader/devkit_notify.py`, vendored by the `[notify]`
gate in `.devkit.toml`): one ntfy topic that reaches the phone and the workstation. The
topic is the machine's `DEVKIT_NTFY_TOPIC`, never a setting of this app.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader import devkit_notify
from d2_trader.models import Notification, utcnow

# The channel name a row's `delivery` records the push under.
CHANNEL = "devkit"

Sender = Callable[[str, str], bool]


@dataclass(frozen=True)
class Message:
    kind: str
    dedupe_key: str
    title: str
    body: str
    url: str | None = None


def topic_configured() -> bool:
    """Whether this machine has a topic to push to; without one the inbox is the only route."""
    return bool(devkit_notify.setting(devkit_notify.TOPIC_ENV))


async def push(message: Message, send: Sender | None = None) -> dict[str, str]:
    """Push to the owner's devices. `{}` when this machine has no topic, so nothing was tried.

    The sender is blocking and never raises, so it runs in a thread and its answer is all
    there is to record.
    """
    if send is None:
        if not topic_configured():
            return {}
        send = devkit_notify.notify
    sent = await asyncio.to_thread(send, message.title, message.body)
    return {CHANNEL: "sent" if sent else "failed"}


async def deliver(
    session: AsyncSession,
    message: Message,
    send: Sender | None = None,
) -> bool:
    """Store and push a message once. Returns False if its key was already used."""
    statement = (
        insert(Notification)
        .values(
            kind=message.kind,
            dedupe_key=message.dedupe_key,
            title=message.title,
            body=message.body,
            url=message.url,
            delivery={},
            created_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=[Notification.dedupe_key])
        .returning(Notification.id)
    )
    inserted = (await session.execute(statement)).scalar_one_or_none()
    if inserted is None:
        return False
    row = await session.get_one(Notification, inserted)
    row.delivery = await push(message, send)
    await session.flush()
    return True


async def recent_notifications(session: AsyncSession, limit: int = 100) -> list[Notification]:
    query = select(Notification).order_by(Notification.created_at.desc()).limit(limit)
    return list((await session.execute(query)).scalars())


async def unread_count(session: AsyncSession) -> int:
    query = select(func.count()).select_from(Notification).where(Notification.read_at.is_(None))
    return (await session.execute(query)).scalar_one()


async def mark_all_read(session: AsyncSession) -> None:
    rows = await session.execute(select(Notification).where(Notification.read_at.is_(None)))
    now = utcnow()
    for row in rows.scalars():
        row.read_at = now
