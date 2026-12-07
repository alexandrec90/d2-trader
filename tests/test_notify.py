import pytest

from d2_trader import devkit_notify
from d2_trader.models import Notification
from d2_trader.services import notify
from d2_trader.services.notify import (
    CHANNEL,
    QUEUED,
    Message,
    deliver,
    digest,
    mark_all_read,
    push_queued,
    queued,
    recent_notifications,
    topic_configured,
    unread_count,
)

MESSAGE = Message("price", "key-1", "Shako: alert reached", "Below 2 Ber.", "/watch/1")


def recorder(answer=True):
    calls = []

    def send(title, message):
        calls.append((title, message))
        return answer

    return calls, send


@pytest.fixture
def with_topic(monkeypatch):
    monkeypatch.setattr(notify, "topic_configured", lambda: True)


def message(n: int, kind: str = "price") -> Message:
    return Message(kind, f"key-{n}", f"Alert {n}", f"Body {n}.")


def row(n: int, kind: str = "price") -> Notification:
    return Notification(id=n, kind=kind, dedupe_key=f"k{n}", title=f"Alert {n}", body=f"Body {n}.")


def test_a_single_message_goes_as_itself():
    assert digest([row(1)]) == ("Alert 1", "Body 1.")


def test_a_few_messages_are_all_named_with_nothing_more_to_see():
    title, body = digest([row(1), row(2)])
    assert title == "2 new alerts"
    assert body == "\N{BULLET} Alert 1\n\N{BULLET} Alert 2"


def test_exactly_the_shown_count_says_no_more():
    _title, body = digest([row(1), row(2), row(3)])
    assert "more" not in body
    assert body.count("\N{BULLET}") == 3


def test_many_messages_name_the_top_three_and_count_the_rest():
    title, body = digest([row(n) for n in range(1, 8)])
    assert title == "7 new alerts"
    assert body.splitlines() == [
        "\N{BULLET} Alert 1",
        "\N{BULLET} Alert 2",
        "\N{BULLET} Alert 3",
        "\N{HORIZONTAL ELLIPSIS}and 4 more on the dashboard",
    ]


def test_the_operators_own_rules_lead_the_digest():
    rows = [row(1, "season"), row(2, "watch_deal"), row(3, "price"), row(4, "unknown")]
    _title, body = digest(rows, shown=4)
    assert body.splitlines() == [
        "\N{BULLET} Alert 3",
        "\N{BULLET} Alert 2",
        "\N{BULLET} Alert 1",
        "\N{BULLET} Alert 4",
    ]


def test_a_topic_is_the_machines_devkit_setting(monkeypatch):
    monkeypatch.undo()  # conftest's guard replaces the function under test.
    monkeypatch.setattr(
        devkit_notify, "setting", lambda name: "t" if name == "DEVKIT_NTFY_TOPIC" else ""
    )
    assert topic_configured() is True
    monkeypatch.setattr(devkit_notify, "setting", lambda name: "")
    assert topic_configured() is False


async def test_delivery_stores_the_message_queued_and_pushes_nothing(session, with_topic):
    assert await deliver(session, MESSAGE) is True
    [stored] = await recent_notifications(session)
    assert stored.title == MESSAGE.title
    assert stored.delivery == {CHANNEL: QUEUED}


async def test_the_same_key_is_only_ever_stored_once(session, with_topic):
    await deliver(session, MESSAGE)
    assert await deliver(session, MESSAGE) is False
    assert len(await queued(session)) == 1


async def test_an_inbox_only_delivery_records_no_channel_and_queues_nothing(session):
    await deliver(session, MESSAGE)
    [stored] = await recent_notifications(session)
    assert stored.delivery == {}
    assert await queued(session) == []


async def test_a_cycle_of_many_messages_is_one_push(session, with_topic):
    for n in range(1, 6):
        await deliver(session, message(n))
    calls, send = recorder()
    assert await push_queued(session, send) == 1
    assert len(calls) == 1
    title, body = calls[0]
    assert title == "5 new alerts"
    assert body.endswith("and 2 more on the dashboard")
    rows = await recent_notifications(session)
    assert {r.delivery[CHANNEL] for r in rows} == {"sent"}


async def test_a_pushed_message_is_not_pushed_again(session, with_topic):
    await deliver(session, MESSAGE)
    calls, send = recorder()
    await push_queued(session, send)
    assert await push_queued(session, send) == 0
    assert len(calls) == 1


async def test_a_quiet_cycle_pushes_nothing(session):
    calls, send = recorder()
    assert await push_queued(session, send) == 0
    assert calls == []


async def test_a_push_devkit_could_not_make_is_recorded_as_failed(session, with_topic):
    await deliver(session, MESSAGE)
    _calls, send = recorder(answer=False)
    await push_queued(session, send)
    [stored] = await recent_notifications(session)
    assert stored.delivery == {CHANNEL: "failed"}


async def test_the_push_goes_through_devkits_sender(session, with_topic, monkeypatch):
    calls, send = recorder()
    monkeypatch.setattr(devkit_notify, "notify", send)
    await deliver(session, MESSAGE)
    await push_queued(session)
    assert calls == [("Shako: alert reached", "Below 2 Ber.")]


async def test_read_state_tracks_the_inbox(session):
    await deliver(session, MESSAGE)
    assert await unread_count(session) == 1
    await mark_all_read(session)
    await session.flush()
    assert await unread_count(session) == 0
