"""A tiny webhook receiver to try the CRM's webhooks: checks each signature and prints the event.

    WEBHOOK_SECRET=whsec_... python webhook_receiver.py 8780

Options: --fail 3   answer 500 to the first 3 requests (to watch the retries)
Python 3.9+, no packages. For a real system, check the signature the same way, answer 2xx quickly
and skip events whose X-Webhook-Id you already handled.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET = os.environ.get("WEBHOOK_SECRET", "")
TOLERANCE = 300  # seconds
seen: set[str] = set()
failures_left = int(sys.argv[sys.argv.index("--fail") + 1]) if "--fail" in sys.argv else 0


def verify(secret: str, header: str, body: bytes) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs(time.time() - timestamp) > TOLERANCE:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - the name http.server calls
        global failures_left
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        event = self.headers.get("X-Webhook-Event", "?")
        event_id = self.headers.get("X-Webhook-Id", "?")
        attempt = self.headers.get("X-Webhook-Attempt", "?")
        if not SECRET or not verify(SECRET, self.headers.get("X-Webhook-Signature", ""), body):
            print(f"✗ {event} {event_id}: bad signature")
            return self._answer(401, {"error": "bad signature"})
        if failures_left > 0:
            failures_left -= 1
            print(f"… {event} {event_id} (try {attempt}): answering 500 on purpose")
            return self._answer(500, {"error": "failing on purpose"})
        repeat = " (a repeat)" if event_id in seen else ""
        seen.add(event_id)
        payload = json.loads(body)
        print(f"✓ {event} {event_id} (try {attempt}){repeat}")
        print("  " + json.dumps(payload.get("data", {}), ensure_ascii=False)[:300])
        return self._answer(200, {"ok": True})

    def _answer(self, code: int, data: dict):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):  # quiet: the prints above say enough
        return


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8780
    if not SECRET:
        print("Set WEBHOOK_SECRET to the webhook's signing secret first.")
        sys.exit(2)
    print(f"Listening on http://127.0.0.1:{port}/ (Ctrl+C stops)")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
