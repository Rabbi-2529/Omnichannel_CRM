"""Send real-time events to browsers over WebSocket.

Every logged-in browser tab keeps one socket (/ws/app/) and is in these groups:
    user_<id>   only that user (all their tabs and devices)
    co_<id>     everyone in one company
    root        every root user

Events are sent only after the database transaction commits, so a browser never receives an event
for data it cannot load yet. On reconnect the browser asks for what it missed (see AppConsumer "sync").
"""

import asyncio
import os
import threading

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.utils import timezone

ROOT_GROUP = "root"


def user_group(user_id: int) -> str:
    return f"user_{user_id}"


def company_group(company_id: int) -> str:
    return f"co_{company_id}"


def scope_group(company_id: int | None) -> str:
    return company_group(company_id) if company_id else ROOT_GROUP


class _SenderLoop:
    """One event loop in a background thread, kept for the life of the process.

    channels-redis keeps its Redis connections per event loop. In a process with no loop of its own
    (a Celery worker, a management command) async_to_sync makes a new loop for every call, so every
    event opened new Redis connections: two thirds of the time an incoming message took in the load
    test. Sending through this loop reuses them."""

    def __init__(self):
        self.pid = os.getpid()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="realtime-sender", daemon=True).start()

    def run(self, coroutine, timeout: float = 15):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)


_sender: _SenderLoop | None = None
_sender_lock = threading.Lock()


def _sender_loop() -> _SenderLoop:
    global _sender  # noqa: PLW0603 - one per process
    if _sender is None or _sender.pid != os.getpid():  # a new one after a fork (Celery prefork)
        with _sender_lock:
            if _sender is None or _sender.pid != os.getpid():
                _sender = _SenderLoop()
    return _sender


def send_now(sends: list[tuple[str, dict]]) -> None:
    """Send [(group, message), ...] in one trip to the channel layer; each group gets its events in
    the order given."""
    layer = get_channel_layer()
    if layer is None or not sends:
        return

    async def send_all():
        if len({group for group, _ in sends}) == len(sends):  # all different groups: no order to keep
            await asyncio.gather(*(layer.group_send(group, message) for group, message in sends))
        else:  # one group twice: its events must arrive in order
            for group, message in sends:
                await layer.group_send(group, message)

    if type(layer).__module__.startswith("channels_redis"):
        _sender_loop().run(send_all())
    else:  # the in-memory layer (tests) belongs to the caller's loop
        async_to_sync(send_all)()


def _send(group: str, message: dict) -> None:
    send_now([(group, message)])


def push(group: str, event: str, data: dict | None = None, *, on_commit: bool = True) -> None:
    """Send `{"type": event, "data": data}` to every socket in `group`."""
    message = {
        "type": "push.event",
        "event": event,
        "data": data or {},
        "ts": timezone.now().isoformat(),
    }
    if on_commit:
        transaction.on_commit(lambda: _send(group, message))
    else:
        _send(group, message)


def push_to_user(user_id: int, event: str, data: dict | None = None, **kwargs) -> None:
    push(user_group(user_id), event, data, **kwargs)


def push_to_users(user_ids, event: str, data: dict | None = None, *, on_commit: bool = True) -> None:
    """The same event to several users at once (one trip to the channel layer)."""
    groups = [user_group(pk) for pk in dict.fromkeys(user_ids)]
    if not groups:
        return
    message = {"type": "push.event", "event": event, "data": data or {}, "ts": timezone.now().isoformat()}
    sends = [(group, message) for group in groups]
    if on_commit:
        transaction.on_commit(lambda: send_now(sends))
    else:
        send_now(sends)


def push_to_company(company_id: int, event: str, data: dict | None = None, **kwargs) -> None:
    push(company_group(company_id), event, data, **kwargs)


def push_to_root(event: str, data: dict | None = None, **kwargs) -> None:
    push(ROOT_GROUP, event, data, **kwargs)


def request_session_check(group: str) -> None:
    """Ask every socket in `group` to re-check its login (after deactivation, suspension,
    "log out other devices"). Sockets whose session is no longer valid are told to log out."""
    message = {"type": "session.check"}
    transaction.on_commit(lambda: _send(group, message))
