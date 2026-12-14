# ruff: noqa: S311 - random picks for simulated users, not secrets
"""Load test (docs/PROJECT_PLAN.md §16): agents online, incoming messages and a campaign at once.

    python manage.py loadtest_seed --agents 200 --contacts 10000      (writes loadtest/seed.json)
    python loadtest/provider_stub.py 8790                              (Telegram + SMS stand-in)
    locust -f loadtest/locustfile.py --headless -u 250 -r 20 -t 10m --csv loadtest/result

Users:
    Agent      one per seeded agent: keeps the real-time socket open (with pings, like a browser
               tab), opens the inbox, the conversation list, conversations, contacts and the
               dashboard, and replies to a conversation now and then.
    Customer   sends Telegram messages to the webhook: INBOUND_PER_USER messages a second each
               (50 customers = 50 messages a second).
    Campaign   one user: starts the seeded 10,000-recipient SMS campaign when the test starts.

Besides the HTTP numbers, "WS  message reached an agent" is the time from a customer's message
hitting the webhook to an agent's socket receiving its alert: the real-time promise, measured.
Mix the users with --class-picker, or set AGENTS / CUSTOMERS (environment) to pick counts.
"""

import itertools
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import gevent
import websocket
from locust import HttpUser, between, constant, constant_throughput, events, task

SEED = json.loads((Path(__file__).parent / "seed.json").read_text(encoding="utf-8"))
INBOUND_PER_USER = float(os.environ.get("INBOUND_PER_USER", "1"))
CUSTOMERS = int(os.environ.get("CUSTOMERS", "50"))
AGENTS = min(int(os.environ.get("AGENTS", str(len(SEED["agents"])))), len(SEED["agents"]))
CONVERSATION = re.compile(r"/app/inbox/([0-9a-f-]{36})/")
MARK = re.compile(r"lt:(\d{13})")

_agent_sessions = itertools.cycle(SEED["agents"][:AGENTS])
_session_lock = threading.Lock()
_update_ids = itertools.count(int(time.time()))


def _fire(name, started_ms, error=None):
    events.request.fire(
        request_type="WS",
        name=name,
        response_time=max(0, time.time() * 1000 - started_ms),
        response_length=0,
        exception=error,
        context={},
    )


class Agent(HttpUser):
    """A logged-in agent with the inbox open."""

    host = SEED["base_url"]
    wait_time = between(2, 8)
    fixed_count = AGENTS

    def on_start(self):
        with _session_lock:
            self.session_key = next(_agent_sessions)
        self.client.cookies.set(SEED["session_cookie"], self.session_key)
        self.conversations = []
        self.client.get("/app/inbox/", name="/app/inbox/")
        self.csrf = self.client.cookies.get(SEED["csrf_cookie"], "")
        self.socket = None
        self.reader = gevent.spawn(self._socket_loop)

    def on_stop(self):
        self.reader.kill(block=False)
        if self.socket is not None:
            self.socket.close()

    def _socket_loop(self):
        url = urlparse(SEED["base_url"])
        ws_url = f"{'wss' if url.scheme == 'https' else 'ws'}://{url.netloc}/ws/app/"
        while True:
            started = time.time() * 1000
            try:
                self.socket = websocket.create_connection(
                    ws_url,
                    cookie=f"{SEED['session_cookie']}={self.session_key}",
                    origin=SEED["base_url"],
                    timeout=40,
                )
                _fire("WS  connect", started)
                last_ping = time.time()
                while True:
                    if time.time() - last_ping > 25:
                        self.socket.send(json.dumps({"type": "ping"}))
                        last_ping = time.time()
                    try:
                        frame = self.socket.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not frame:
                        raise ConnectionError("socket closed")
                    self._on_frame(json.loads(frame))
            except gevent.GreenletExit:
                return
            except Exception as error:  # count it, wait, reconnect (as the browser does)
                _fire("WS  connect", started, error)
                gevent.sleep(3)

    def _on_frame(self, frame):
        kind, data = frame.get("type"), frame.get("data") or {}
        if kind == "inbox.alert":
            found = MARK.search(data.get("preview", ""))
            if found:
                _fire("WS  message reached an agent", int(found.group(1)))
            if data.get("conversation") and len(self.conversations) < 50:
                self.conversations.append(data["conversation"])

    @task(4)
    def inbox(self):
        self.client.get("/app/inbox/list/?folder=all", name="/app/inbox/list/")

    def _call(self, method, cid, path, name, **kwargs):
        """A new conversation is offered to every agent, then given to one: for the others it is
        gone (404). That is the visibility rule working, not an error: forget it and go on."""
        with self.client.request(
            method, f"/app/inbox/{cid}/{path}", name=name, catch_response=True, **kwargs
        ) as r:
            if r.status_code == 404:
                r.success()
                if cid in self.conversations:
                    self.conversations.remove(cid)
                return False
            return True

    @task(2)
    def open_conversation(self):
        if not self.conversations:
            page = self.client.get("/app/inbox/", name="/app/inbox/")
            self.conversations = list(dict.fromkeys(CONVERSATION.findall(page.text)))[:50]
        if self.conversations:
            cid = random.choice(self.conversations)
            if self._call("GET", cid, "messages/", "/app/inbox/[id]/messages/"):
                self._call("GET", cid, "side/", "/app/inbox/[id]/side/")

    @task(1)
    def reply(self):
        if not self.conversations:
            return
        self._call(
            "POST",
            random.choice(self.conversations),
            "send/",
            "/app/inbox/[id]/send/",
            data={"body": "Thanks, we are on it.", "client_id": f"lt-{random.getrandbits(48):x}"},
            headers={"X-CSRFToken": self.csrf, "Referer": SEED["base_url"] + "/app/inbox/"},
        )

    @task(1)
    def contacts(self):
        self.client.get("/app/contacts/", name="/app/contacts/")

    @task(1)
    def dashboard(self):
        self.client.get("/app/", name="/app/")


class Customer(HttpUser):
    """Customers writing on Telegram: each sends INBOUND_PER_USER messages a second."""

    host = SEED["base_url"]
    wait_time = constant_throughput(INBOUND_PER_USER)
    fixed_count = CUSTOMERS

    @task
    def write(self):
        chat = random.randint(1, 5000)
        now_ms = int(time.time() * 1000)
        update = {
            "update_id": next(_update_ids),
            "message": {
                "message_id": random.getrandbits(31),
                "date": now_ms // 1000,
                "chat": {"id": 7_000_000 + chat, "type": "private"},
                "from": {"id": 7_000_000 + chat, "is_bot": False, "first_name": f"Customer {chat}"},
                "text": f"Hello, is it in stock? lt:{now_ms}",
            },
        }
        self.client.post(
            SEED["telegram"]["url"],
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": SEED["telegram"]["secret"]},
            name="/webhooks/telegram/[id]/",
        )


class Campaign(HttpUser):
    """Starts the 10,000-recipient SMS campaign at the beginning of the test, then waits."""

    host = SEED["base_url"]
    wait_time = constant(3600)
    fixed_count = 1

    def on_start(self):
        self.client.cookies.set(SEED["session_cookie"], SEED["owner"])
        page = self.client.get(f"/app/campaigns/{SEED['campaign']}/", name="/app/campaigns/[id]/")
        csrf = self.client.cookies.get(SEED["csrf_cookie"], "")
        if page.status_code == 200:
            self.client.post(
                f"/app/campaigns/{SEED['campaign']}/launch/",
                data={"when": "now"},
                headers={"X-CSRFToken": csrf, "Referer": SEED["base_url"] + "/app/campaigns/"},
                name="/app/campaigns/[id]/launch/",
            )

    @task
    def idle(self):
        pass
