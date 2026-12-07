"""Telling the operator: a push through devkit, and nothing on the dashboard.

The push is devkit's one sender (`d2_trader/devkit_notify.py`, vendored by the `[notify]`
gate in `.devkit.toml`): one ntfy topic that reaches the phone and the workstation. The
topic is the machine's `DEVKIT_NTFY_TOPIC`, never a setting of this app. Every message is
still stored, so its key fires it only once.

**One push per worker cycle, however much fired.** `deliver` stores each message and
marks it queued; `push_queued`, at the end of the cycle, sends a single push
naming the top few and counting the rest. A queued row is only ever
one a job committed, so a job that rolled back pushes nothing.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from d2_trader import devkit_notify
from d2_trader.models import Notification, utcnow

# The channel name a row's `delivery` records the push under.
CHANNEL = "devkit"
QUEUED = "queued"
# How many messages a digest names before "and N more".
DIGEST_SHOWN = 3
# Which kinds lead a digest: the operator's own rules first, then money, then the calendar.
KIND_RANK = ("price", "rune_deal", "watch_deal", "terror_zone", "season", "source")

Sender = Callable[[str, str], bool]


@dataclass(frozen=True)
class Message:
    kind: str
    dedupe_key: str
    title: str
    body: str
    url: str | None = None


def topic_configured() -> bool:
    """Whether this machine has a topic to push to; without one nothing is sent."""
    return bool(devkit_notify.setting(devkit_notify.TOPIC_ENV))


def _rank(kind: str) -> int:
    return KIND_RANK.index(kind) if kind in KIND_RANK else len(KIND_RANK)


def digest(rows: Sequence[Notification], shown: int = DIGEST_SHOWN) -> tuple[str, str]:
    """One push's title and body for everything a cycle stored.

    A single message goes as itself. More name the top `shown`, by `KIND_RANK` then in
    the order they fired, and say how many more there were.
    """
    if len(rows) == 1:
        return rows[0].title, rows[0].body
    ordered = sorted(rows, key=lambda row: (_rank(row.kind), row.id))
    lines = [f"\N{BULLET} {row.title}" for row in ordered[:shown]]
    rest = len(rows) - shown
    if rest > 0:
        lines.append(f"\N{HORIZONTAL ELLIPSIS}and {rest} more")
    return f"{len(rows)} new alerts", "\n".join(lines)


async def deliver(session: AsyncSession, message: Message) -> bool:
    """Store a message once, queued for this cycle's push when this machine has a topic.

    Returns False if its key was already used. Without a topic nothing is sent, and the
    row records no channel.
    """
    delivery = {CHANNEL: QUEUED} if topic_configured() else {}
    statement = (
        insert(Notification)
        .values(
            kind=message.kind,
            dedupe_key=message.dedupe_key,
            title=message.title,
            body=message.body,
            url=message.url,
            delivery=delivery,
            created_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=[Notification.dedupe_key])
        .returning(Notification.id)
    )
    return (await session.execute(statement)).scalar_one_or_none() is not None


async def queued(session: AsyncSession) -> list[Notification]:
    query = (
        select(Notification)
        .where(Notification.delivery[CHANNEL].as_string() == QUEUED)
        .order_by(Notification.id)
    )
    return list((await session.execute(query)).scalars())


async def push_queued(session: AsyncSession, send: Sender | None = None) -> int:
    """Send everything queued as one push, and record its outcome on each row.

    Returns how many pushes were tried: 0 or 1. The sender is blocking and never raises,
    so it runs in a thread and its answer is all there is to record.
    """
    rows = await queued(session)
    if not rows:
        return 0
    title, body = digest(rows)
    sent = await asyncio.to_thread(send or devkit_notify.notify, title, body)
    for row in rows:
        row.delivery = {CHANNEL: "sent" if sent else "failed"}
    await session.flush()
    return 1


async def recent_notifications(session: AsyncSession, limit: int = 100) -> list[Notification]:
    query = select(Notification).order_by(Notification.created_at.desc()).limit(limit)
    return list((await session.execute(query)).scalars())

