"""Use the CRM API from Python: no packages needed (Python 3.9+).

    CRM_URL=https://crm.example.com CRM_API_KEY=ock_... python api_example.py +8801712345678

What it does:
  1. checks the key (GET /api/v1/),
  2. adds a contact for that number, or finds the one that has it (POST /contacts/, 409 = exists),
  3. finds a connected SMS channel (GET /channels/),
  4. sends a message (POST /messages/, with an Idempotency-Key),
  5. follows the message until it is sent, delivered or failed (GET /messages/<id>/).

WhatsApp instead of SMS: add --whatsapp. Writing first on WhatsApp needs an approved template:
    WHATSAPP_TEMPLATE="order_update:en:Rahim,1042" python api_example.py +8801712345678 --whatsapp
(name:language:values separated by commas). The key needs contacts:write and messages:send.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("CRM_URL", "http://localhost:8100").rstrip("/") + "/api/v1"
if not BASE.startswith(("http://", "https://")):
    sys.exit("CRM_URL must start with http:// or https://")
KEY = os.environ.get("CRM_API_KEY", "")


def call(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    """(status, JSON answer). Waits and tries again when the rate limit is reached."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 - BASE is the CRM's http(s) address
        BASE + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    for _try in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            answer = json.loads(raw) if raw else {}
            if exc.code == 429:
                wait = int(exc.headers.get("Retry-After", "5"))
                print(f"  rate limited, waiting {wait}s")
                time.sleep(wait)
                continue
            return exc.code, answer
    return 429, {"error": {"code": "rate_limited", "message": "Still rate limited."}}


def fail(step: str, status: int, answer) -> None:
    error = (answer or {}).get("error", {})
    print(f"✗ {step}: {status} {error.get('code', '')}: {error.get('message', answer)}")
    if error.get("fields"):
        print("  ", json.dumps(error["fields"], ensure_ascii=False))
    sys.exit(1)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    whatsapp = "--whatsapp" in sys.argv
    if not KEY or not args:
        print(__doc__)
        sys.exit(2)
    mobile = args[0]

    status, me = call("GET", "/")
    if status != 200:
        fail("Checking the key", status, me)
    print(f"✓ Key “{me['key']}” of {me['company']} ({', '.join(me['scopes'])})")

    status, contact = call(
        "POST",
        "/contacts/",
        {"full_name": "API example", "mobile": mobile, "tags": ["API example"], "lifecycle_stage": "lead"},
    )
    if status == 201:
        contact_id = contact["id"]
        print(f"✓ Contact added: {contact['full_name']} {contact['mobile']} ({contact_id})")
    elif status == 409:
        contact_id = contact["error"]["existing"]
        print(f"✓ Contact already there ({contact_id})")
    else:
        fail("Adding the contact", status, contact)

    wanted = "whatsapp" if whatsapp else "sms"
    status, channels = call("GET", "/channels/")
    if status != 200:
        fail("Listing channels", status, channels)
    channel = next((c for c in channels if c["type"] == wanted and c["status"] == "connected"), None)
    if channel is None:
        print(f"✗ No connected {wanted} channel. Connect one in Settings → Channels.")
        sys.exit(1)
    print(f"✓ Channel: {channel['name']} ({channel['type']})")

    body = {"channel": channel["id"], "contact": contact_id, "text": "Hello from the API example 👋"}
    if whatsapp and os.environ.get("WHATSAPP_TEMPLATE"):
        name, language, values = (os.environ["WHATSAPP_TEMPLATE"].split(":", 2) + [""])[:3]
        body = {
            "channel": channel["id"],
            "contact": contact_id,
            "template": {
                "name": name,
                "language": language,
                "variables": [v for v in values.split(",") if v],
            },
        }
    status, message = call(
        "POST", "/messages/", body, {"Idempotency-Key": f"example-{uuid.uuid4().hex[:12]}"}
    )
    if status not in (200, 201):
        fail("Sending", status, message)
    print(f"✓ Message queued ({message['id']}) in conversation {message['conversation']}")

    for _try in range(15):
        status, message = call("GET", f"/messages/{message['id']}/")
        print(f"  status: {message['status']}{' — ' + message['error'] if message.get('error') else ''}")
        if message["status"] in ("sent", "delivered", "read", "failed"):
            break
        time.sleep(2)
    print("✓ Done" if message["status"] != "failed" else "✗ The message failed")


if __name__ == "__main__":
    main()
