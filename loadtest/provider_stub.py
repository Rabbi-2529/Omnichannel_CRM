"""Stand-in for the providers during a load test: Telegram's Bot API and the SMS API.

    python loadtest/provider_stub.py 8790

Start the web server and the Celery worker with TELEGRAM_API_URL=http://127.0.0.1:8790/telegram;
loadtest_seed points the SMS channel at http://127.0.0.1:8790/sms. Everything is answered at once
and nothing is sent anywhere. Counts are printed every 10 seconds.
"""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

COUNTS = {"telegram": 0, "sms_calls": 0, "sms_numbers": 0}
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path.startswith("/telegram/"):
            with LOCK:
                COUNTS["telegram"] += 1
                n = COUNTS["telegram"]
            body = {"ok": True, "result": {"message_id": n, "date": int(time.time())}}
        elif self.path.startswith("/sms/"):
            form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            action = self.path.rstrip("/").rsplit("/", 1)[-1]
            numbers = [x for x in (form.get("contacts") or "").split(",") if x]
            if action == "send":
                with LOCK:
                    COUNTS["sms_calls"] += 1
                    COUNTS["sms_numbers"] += len(numbers)
                    cid = f"L{COUNTS['sms_calls']:07d}"
                body = {"code": "445000", "campaign_id": cid}
            elif action == "balance":
                body = {"code": "445000", "balance": "99999 tk"}
            else:  # sms-campaign-report: everything was delivered
                body = {
                    "code": "445000",
                    "reports": [
                        {"number": x, "send_status": "sent", "success": True, "delivery_report": "DELIVERED"}
                        for x in numbers
                    ],
                }
        else:
            body = {"ok": False}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST

    def log_message(self, *args):
        pass


def report():
    while True:
        time.sleep(10)
        print(time.strftime("%H:%M:%S"), COUNTS, flush=True)


if __name__ == "__main__":
    threading.Thread(target=report, daemon=True).start()
    ThreadingHTTPServer(
        ("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8790), Handler
    ).serve_forever()
