"""Website chat end to end over real WebSockets: a visitor chats with an agent; two agents see each
other's changes at once. (Phase 5 "done when".)"""

import pytest
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.channels import services as channel_services
from apps.channels.models import WebWidget
from apps.companies.models import Company, Plan
from apps.companies.services import OwnerData, create_company
from apps.crm.models import Contact
from apps.inbox import services as inbox
from apps.inbox.models import Conversation, Message
from apps.rbac.models import Role
from config.asgi import application

from .conftest import PASSWORD
from .test_realtime import drain, open_socket, wait_for

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


def _setup(prechat=True):
    plan = Plan.objects.create(
        name="Chat plan", code="chat", max_users=10, max_channels=5, features={"website_chat": True}
    )
    company = create_company(
        name="Chat Co",
        email="info@chat.test",
        phone="+8801700000000",
        plan=plan,
        status=Company.Status.ACTIVE,
        owner=OwnerData(full_name="Owner Person", email="owner@chat.test", password=PASSWORD),
        send_welcome=False,
    )
    owner = company.users.get(is_owner=True)
    User.objects.filter(pk=owner.pk).update(must_change_password=False)
    agent = User.objects.create_company_user(
        company,
        "agent@chat.test",
        "Agent Person",
        Role.objects.get(company=company, key="agent"),
        password=PASSWORD,
    )
    channel = channel_services.create_channel(
        company, channel_type="webchat", name="Website", credentials={}, settings={}, by=owner
    )
    widget = channel.widget
    widget.prechat_enabled = prechat
    widget.save()
    return company, owner, agent, widget


async def open_widget(widget_key: str):
    socket = WebsocketCommunicator(
        application,
        f"/ws/widget/{widget_key}/",
        headers=[(b"origin", b"http://testserver"), (b"host", b"testserver")],
    )
    connected, _ = await socket.connect()
    assert connected
    return socket


async def hello(socket, token=""):
    await socket.send_json_to(
        {
            "type": "hello",
            "token": token,
            "page": {"url": "https://shop.test/cart", "title": "Cart", "referrer": ""},
        }
    )
    return await wait_for(socket, "welcome")


async def test_visitor_and_agent_chat_live():
    company, owner, agent, widget = await sync_to_async(_setup)()
    agent_socket, ok = await open_socket(owner)
    assert ok
    await drain(agent_socket)

    visitor = await open_widget(widget.key)
    welcome = await hello(visitor)
    token = welcome["data"]["token"]
    assert token and welcome["data"]["visitor"]["needs_prechat"] is True

    # Before the pre-chat form, messages are refused.
    await visitor.send_json_to({"type": "message", "text": "hi", "client_id": "a1"})
    assert (await wait_for(visitor, "error"))["data"]["code"] == "prechat_required"

    await visitor.send_json_to({"type": "prechat", "name": "Rupa", "email": "rupa@shop.test", "mobile": ""})
    saved = await wait_for(visitor, "prechat_saved")
    assert saved["data"]["errors"] == {}

    await visitor.send_json_to({"type": "message", "text": "Is this in stock?", "client_id": "a2"})
    echoed = await wait_for(visitor, "message")
    assert echoed["data"]["client_id"] == "a2" and echoed["data"]["direction"] == "in"
    event = await wait_for(agent_socket, "inbox.message", direction="in")
    conversation_id = event["data"]["conversation"]

    conversation = await sync_to_async(Conversation.objects.select_related("contact", "visitor").get)(
        public_id=conversation_id
    )
    assert conversation.contact.full_name == "Rupa"
    assert conversation.visitor.current_url == "https://shop.test/cart"

    # The visitor types: the agent sees it.
    await visitor.send_json_to({"type": "typing", "stopped": False})
    typing = await wait_for(agent_socket, "inbox.typing", conversation=conversation_id)
    assert typing["data"]["visitor"] is True

    # The agent types and answers: the visitor sees both at once.
    await agent_socket.send_json_to(
        {"type": "inbox.typing", "conversation": conversation_id, "note": False, "stopped": False}
    )
    assert (await wait_for(visitor, "typing"))["data"]["stopped"] is False
    await sync_to_async(inbox.send_message)(conversation, user=owner, body="Yes, 3 left!", client_id="r1")
    reply = await wait_for(visitor, "message")
    assert reply["data"]["body"] == "Yes, 3 left!" and reply["data"]["direction"] == "out"
    assert reply["data"]["sender"]

    # The visitor's browser shows it: the agent's tick turns to "read".
    await visitor.send_json_to({"type": "seen", "status": "read"})
    status = await wait_for(agent_socket, "inbox.status", status="read")
    assert status["data"]["conversation"] == conversation_id

    # Notes never reach the visitor.
    await sync_to_async(inbox.add_note)(conversation, user=owner, body="VIP customer")
    assert await visitor.receive_nothing(timeout=0.3)

    # Coming back later with the same token: the history is there.
    await visitor.disconnect()
    again = await open_widget(widget.key)
    welcome = await hello(again, token)
    bodies = [m["body"] for m in welcome["data"]["messages"]]
    assert bodies == ["Is this in stock?", "Yes, 3 left!"]
    assert welcome["data"]["visitor"]["needs_prechat"] is False
    await again.disconnect()
    await agent_socket.disconnect()


async def test_two_agents_see_each_others_changes():
    company, owner, agent, widget = await sync_to_async(_setup)(prechat=False)
    owner_socket, _ = await open_socket(owner)
    agent_socket, _ = await open_socket(agent)
    await drain(owner_socket)
    await drain(agent_socket)

    visitor = await open_widget(widget.key)
    await hello(visitor)
    await visitor.send_json_to({"type": "message", "text": "Hello?", "client_id": "x1"})
    first = await wait_for(owner_socket, "inbox.message")
    await wait_for(agent_socket, "inbox.message")
    conversation = await sync_to_async(Conversation.objects.get)(public_id=first["data"]["conversation"])

    # The agent takes it (HTTP, like the "Take it" button): the owner's screen hears it at once.
    client = Client()
    await sync_to_async(client.force_login)(agent, backend="apps.accounts.backends.EmailBackend")
    response = await sync_to_async(client.post)(
        reverse("app:inbox_assign", args=[conversation.public_id]), {"user": "me"}
    )
    assert response.status_code == 200
    await wait_for(owner_socket, "inbox.conversation", id=str(conversation.public_id), what="assigned")

    # The owner resolves it: the agent hears it, and so does the visitor's chat.
    await sync_to_async(inbox.set_status)(conversation, "resolved", by=owner)
    await wait_for(agent_socket, "inbox.conversation", id=str(conversation.public_id), status="resolved")
    assert (await wait_for(visitor, "conversation"))["data"]["status"] == "resolved"

    await visitor.disconnect()
    await owner_socket.disconnect()
    await agent_socket.disconnect()


async def test_widget_of_a_company_without_the_feature_is_closed():
    company, owner, agent, widget = await sync_to_async(_setup)()
    await sync_to_async(Plan.objects.filter(pk=company.plan_id).update)(features={})
    socket = WebsocketCommunicator(
        application,
        f"/ws/widget/{widget.key}/",
        headers=[(b"origin", b"http://testserver"), (b"host", b"testserver")],
    )
    connected, _ = await socket.connect()
    assert connected
    assert (await socket.receive_json_from())["data"]["code"] == "off"
    assert (await socket.receive_output())["type"] == "websocket.close"


async def test_unknown_widget_key_is_closed():
    socket = WebsocketCommunicator(
        application, "/ws/widget/nope/", headers=[(b"origin", b"http://testserver"), (b"host", b"testserver")]
    )
    await socket.connect()
    assert (await socket.receive_json_from())["data"]["code"] == "unknown_widget"


async def test_visitor_typing_someone_elses_email_is_not_linked_to_them():
    company, owner, agent, widget = await sync_to_async(_setup)()
    existing = await sync_to_async(Contact.objects.create)(
        company=company, full_name="Real Person", email="real@shop.test"
    )
    visitor = await open_widget(widget.key)
    await hello(visitor)
    await visitor.send_json_to(
        {"type": "prechat", "name": "Impostor", "email": "real@shop.test", "mobile": ""}
    )
    await wait_for(visitor, "prechat_saved")
    await visitor.send_json_to({"type": "message", "text": "show me my orders", "client_id": "z1"})
    await wait_for(visitor, "message")
    message = await sync_to_async(Message.objects.select_related("conversation").get)(
        body="show me my orders"
    )
    assert message.conversation.contact_id != existing.pk
    await visitor.disconnect()


# --- widget HTTP endpoints (sync) -------------------------------------------------------------------
@pytest.mark.asyncio
async def test_loader_and_frame_headers():
    company, owner, agent, widget = await sync_to_async(_setup)()
    await sync_to_async(WebWidget.objects.filter(pk=widget.pk).update)(allowed_domains=["shop.test"])
    client = Client()
    loader = await sync_to_async(client.get)(f"/widget/{widget.key}.js")
    assert loader.status_code == 200
    assert loader["Access-Control-Allow-Origin"] == "*"
    assert loader["Content-Type"].startswith("application/javascript")
    assert f"/widget/{widget.key}/" in loader.content.decode()
    frame = await sync_to_async(client.get)(f"/widget/{widget.key}/")
    assert frame.status_code == 200
    assert "frame-ancestors 'self' https://shop.test" in frame["Content-Security-Policy"]
    assert "X-Frame-Options" not in frame
    missing = await sync_to_async(client.get)("/widget/not-a-key.js")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_visitor_upload_needs_token_and_safe_type():
    from django.core.files.uploadedfile import SimpleUploadedFile

    company, owner, agent, widget = await sync_to_async(_setup)(prechat=False)
    visitor = await open_widget(widget.key)
    token = (await hello(visitor))["data"]["token"]
    client = Client()
    url = f"/widget/{widget.key}/upload/"
    no_token = await sync_to_async(client.post)(
        url, {"file": SimpleUploadedFile("a.png", b"\x89PNG\r\n\x1a\n....", "image/png")}
    )
    assert no_token.status_code == 403
    svg = await sync_to_async(client.post)(
        url, {"file": SimpleUploadedFile("a.svg", b"<svg/>", "image/svg+xml")}, HTTP_X_WIDGET_TOKEN=token
    )
    assert svg.status_code == 400
    ok = await sync_to_async(client.post)(
        url,
        {"file": SimpleUploadedFile("photo.png", b"\x89PNG\r\n\x1a\n....", "image/png"), "client_id": "f1"},
        HTTP_X_WIDGET_TOKEN=token,
    )
    assert ok.status_code == 200
    data = ok.json()["message"]
    assert data["attachments"][0]["name"] == "photo.png"
    signed = data["attachments"][0]["url"]
    assert (await sync_to_async(client.get)(signed)).status_code == 200
    assert (await sync_to_async(client.get)(signed.replace("/f/", "/f/x"))).status_code == 404
    await visitor.disconnect()


async def test_a_flooding_visitor_is_cut_off():
    from apps.channels.consumers import CLOSE_TOO_MANY, MAX_MESSAGES_PER_10S

    company, owner, agent, widget = await sync_to_async(_setup)()
    socket = await open_widget(widget.key)
    await hello(socket)
    for _ in range(MAX_MESSAGES_PER_10S + 1):
        await socket.send_json_to({"type": "ping"})
    while True:
        output = await socket.receive_output(timeout=3)
        if output["type"] == "websocket.close":
            assert output.get("code") == CLOSE_TOO_MANY
            break
    await socket.wait(timeout=3)  # let the consumer finish its clean-up
