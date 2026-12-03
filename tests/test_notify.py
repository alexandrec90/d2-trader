from d2_trader import devkit_notify
from d2_trader.services import notify
from d2_trader.services.notify import (
    CHANNEL,
    Message,
    deliver,
    mark_all_read,
    push,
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


async def test_the_owner_hears_the_title_and_body():
    calls, send = recorder()
    assert await push(MESSAGE, send) == {CHANNEL: "sent"}
    assert calls == [("Shako: alert reached", "Below 2 Ber.")]


async def test_a_send_devkit_could_not_make_is_recorded_as_failed():
    _calls, send = recorder(answer=False)
    assert await push(MESSAGE, send) == {CHANNEL: "failed"}


async def test_no_topic_on_this_machine_tries_nothing():
    # conftest's guard: no topic, and the real sender refuses if reached.
    assert await push(MESSAGE) == {}


async def test_with_a_topic_the_push_goes_through_devkits_sender(monkeypatch):
    calls, send = recorder()
    monkeypatch.setattr(notify, "topic_configured", lambda: True)
    monkeypatch.setattr(devkit_notify, "notify", send)
    assert await push(MESSAGE) == {CHANNEL: "sent"}
    assert calls == [("Shako: alert reached", "Below 2 Ber.")]


def test_a_topic_is_the_machines_devkit_setting(monkeypatch):
    monkeypatch.undo()  # conftest's guard replaces the function under test.
    monkeypatch.setattr(
        devkit_notify, "setting", lambda name: "t" if name == "DEVKIT_NTFY_TOPIC" else ""
    )
    assert topic_configured() is True
    monkeypatch.setattr(devkit_notify, "setting", lambda name: "")
    assert topic_configured() is False


async def test_delivery_stores_the_message_and_its_outcome(session):
    _calls, send = recorder()
    assert await deliver(session, MESSAGE, send) is True
    [row] = await recent_notifications(session)
    assert row.title == MESSAGE.title
    assert row.delivery == {CHANNEL: "sent"}


async def test_the_same_key_is_only_ever_delivered_once(session):
    calls, send = recorder()
    await deliver(session, MESSAGE, send)
    assert await deliver(session, MESSAGE, send) is False
    assert len(calls) == 1


async def test_an_inbox_only_delivery_records_no_channel(session):
    await deliver(session, MESSAGE)
    [row] = await recent_notifications(session)
    assert row.delivery == {}


async def test_read_state_tracks_the_inbox(session):
    await deliver(session, MESSAGE)
    assert await unread_count(session) == 1
    await mark_all_read(session)
    await session.flush()
    assert await unread_count(session) == 0
