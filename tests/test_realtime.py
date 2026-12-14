"""Real WebSocket tests: the full ASGI stack (origin check, session cookie, auth) and the consumer."""

import asyncio

import pytest
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import Client

from apps.accounts.services import deactivate_user, set_availability
from apps.companies.models import Company
from apps.companies.services import set_company_status
from apps.notifications.services import notify
from config.asgi import application

from .conftest import BACKEND

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


def _session_cookie(user) -> str:
    client = Client()
    client.force_login(user, backend=BACKEND)
    return client.cookies["sessionid"].value


async def open_socket(user=None, origin=b"http://testserver"):
    headers = [(b"origin", origin), (b"host", b"testserver")]
    if user is not None:
        cookie = await sync_to_async(_session_cookie)(user)
        headers.append((b"cookie", f"sessionid={cookie}".encode()))
    socket = WebsocketCommunicator(application, "/ws/app/", headers=headers)
    connected, _ = await socket.connect()
    return socket, connected


async def wait_for(socket, kind, timeout=2, **match):
    """Read messages until one of type `kind` (and with data matching `match`) arrives."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        remaining = end - loop.time()
        if remaining <= 0:
            raise AssertionError(f"no {kind} message")
        message = await socket.receive_json_from(timeout=remaining)
        data = message.get("data") or {}
        if message["type"] == kind and all(data.get(k) == v for k, v in match.items()):
            return message


async def drain(socket):
    """Throw away everything already sent to this socket."""
    while not await socket.receive_nothing(timeout=0.2):
        await socket.receive_output()


async def test_anonymous_is_told_to_log_in(db):
    socket, connected = await open_socket()
    assert connected
    assert (await socket.receive_json_from())["type"] == "force_logout"
    assert (await socket.receive_output())["type"] == "websocket.close"


async def test_foreign_origin_is_refused(owner):
    socket, connected = await open_socket(owner, origin=b"http://evil.example")
    assert not connected


async def test_hello_presence_and_ping(owner):
    socket, connected = await open_socket(owner)
    assert connected
    hello = await wait_for(socket, "hello")
    assert hello["data"]["user_id"] == owner.pk
    snapshot = await wait_for(socket, "presence.snapshot")
    assert owner.pk in snapshot["data"]["online"]
    await socket.send_json_to({"type": "ping"})
    assert (await wait_for(socket, "pong"))["type"] == "pong"
    await socket.disconnect()


async def test_colleagues_see_each_other_come_and_go(owner, agent):
    owner_socket, _ = await open_socket(owner)
    await wait_for(owner_socket, "presence.snapshot")

    agent_socket, _ = await open_socket(agent)
    changed = await wait_for(owner_socket, "presence.changed", user_id=agent.pk)
    assert changed["data"] == {"user_id": agent.pk, "online": True, "availability": "online"}

    await sync_to_async(set_availability)(agent, "away")
    away = await wait_for(owner_socket, "presence.availability")
    assert away["data"] == {"user_id": agent.pk, "availability": "away"}

    await agent_socket.disconnect()
    gone = await wait_for(owner_socket, "presence.changed", user_id=agent.pk)
    assert gone["data"]["user_id"] == agent.pk and gone["data"]["online"] is False
    await owner_socket.disconnect()


async def test_other_company_hears_nothing(owner, other_company):
    stranger = await sync_to_async(other_company.users.get)()
    stranger_socket, _ = await open_socket(stranger)
    await wait_for(stranger_socket, "presence.snapshot")

    owner_socket, _ = await open_socket(owner)
    await wait_for(owner_socket, "presence.snapshot")
    await drain(stranger_socket)  # its own "came online"
    await sync_to_async(notify)(owner, title="Private")
    await wait_for(owner_socket, "notification.new")

    assert await stranger_socket.receive_nothing(timeout=0.3)
    await stranger_socket.disconnect()
    await owner_socket.disconnect()


async def test_notification_arrives_instantly_in_every_tab(owner):
    tab1, _ = await open_socket(owner)
    tab2, _ = await open_socket(owner)
    await wait_for(tab1, "presence.snapshot")
    await wait_for(tab2, "presence.snapshot")

    await sync_to_async(notify)(owner, title="New chat", body="Hello", link="/app/")
    for tab in (tab1, tab2):
        event = await wait_for(tab, "notification.new")
        assert event["data"]["title"] == "New chat"
        assert event["data"]["unread_count"] == 1
    await tab1.disconnect()
    await tab2.disconnect()


async def test_sync_returns_missed_notifications(owner):
    first = await sync_to_async(notify)(owner, title="While you were away 1")
    await sync_to_async(notify)(owner, title="While you were away 2")
    socket, _ = await open_socket(owner)
    await wait_for(socket, "presence.snapshot")
    await socket.send_json_to({"type": "sync", "notifications_after": first.pk})
    sync = await wait_for(socket, "sync")
    assert [n["title"] for n in sync["data"]["notifications"]] == ["While you were away 2"]
    assert sync["data"]["unread_count"] == 2
    await socket.disconnect()


async def test_deactivated_user_is_logged_out_live(owner, agent):
    socket, _ = await open_socket(agent)
    await wait_for(socket, "presence.snapshot")
    await sync_to_async(deactivate_user)(agent, by=owner)
    assert (await wait_for(socket, "force_logout"))["type"] == "force_logout"


async def test_suspending_company_logs_everyone_out_live(company, owner, agent):
    sockets = [(await open_socket(user))[0] for user in (owner, agent)]
    for socket in sockets:
        await wait_for(socket, "presence.snapshot")
    await sync_to_async(set_company_status)(company, Company.Status.SUSPENDED)
    for socket in sockets:
        assert (await wait_for(socket, "force_logout"))["type"] == "force_logout"


async def test_unknown_message_type(owner):
    socket, _ = await open_socket(owner)
    await wait_for(socket, "presence.snapshot")
    await socket.send_json_to({"type": "hack"})
    assert (await wait_for(socket, "error"))["type"] == "error"
    await socket.disconnect()


async def _closed_with(socket, code: int, timeout: float = 3) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        output = await socket.receive_output(timeout=end - loop.time())
        if output["type"] == "websocket.close":
            return output.get("code") == code
    return False


async def test_a_flooding_socket_is_closed(owner):
    from apps.notifications.consumers import CLOSE_TOO_MANY, MAX_MESSAGES_PER_10S

    socket, connected = await open_socket(owner)
    assert connected
    await drain(socket)
    for _ in range(MAX_MESSAGES_PER_10S + 1):
        await socket.send_json_to({"type": "ping"})
    assert await _closed_with(socket, CLOSE_TOO_MANY)
    await socket.wait(timeout=3)  # let the consumer finish its clean-up
