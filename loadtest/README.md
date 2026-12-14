# Load test

The plan's target (docs/PROJECT_PLAN.md §16): **200 agents online, 50 incoming messages a second,
and a 10,000-recipient campaign, all at the same time.**

Run the full-size test on a **test server built like production** (deploy/), with Locust on a
*different* machine. Never run it against the live server: it makes a company with fake data.

## Run it

```bash
# 1. Locust in its own environment (gevent must not mix with the app's packages)
python -m venv .venv-load && .venv-load/bin/pip install -r requirements/load.txt

# 2. On the test server: a stand-in for Telegram and the SMS API, so nothing reaches a provider
python loadtest/provider_stub.py 8790
#    and start the web server + workers with TELEGRAM_API_URL=http://127.0.0.1:8790/telegram

# 3. The data: Load Test Ltd with 200 agents, 10,000 contacts, a draft SMS campaign
python manage.py loadtest_seed --agents 200 --contacts 10000 --base-url https://crm-test.example.com \
    --i-know-this-is-not-live          # DEBUG is off on a test server
#    copy loadtest/seed.json to the Locust machine (it holds session cookies: delete it afterwards)

# 4. The test: 200 agents + 50 customers writing 1 message a second each + the campaign
locust -f loadtest/locustfile.py --headless -u 251 -r 25 -t 10m --csv loadtest/result

# 5. Clean up
python manage.py loadtest_seed --remove --i-know-this-is-not-live
```

`AGENTS`, `CUSTOMERS` and `INBOUND_PER_USER` (environment) change the mix.

## What to read

| Line | Meaning | Good |
|---|---|---|
| `POST /webhooks/telegram/[id]/` | a provider handing us a message | p95 < 500 ms, no errors |
| `WS  message reached an agent` | webhook in → agent's socket has the alert | p95 < 3 s and **not growing** |
| `WS  connect` | an agent's socket opening | no errors |
| `GET /app/inbox/...` | agents working | p95 < 1 s |
| System page, queue `inbound` | waiting incoming messages | stays near 0 |
| campaign page | 10,000 SMS at 1,000 a minute | done in about 10 minutes |

If "message reached an agent" keeps growing, the live worker cannot keep up: raise
`WORKER_LIVE_CONCURRENCY` (or add a server) and run again.

## Results on the development PC (2026-12-14)

A scaled-down run on the development PC (Windows, 4 cores, 8 GB, PostgreSQL and Redis in Docker,
Locust on the same machine): 30 agents, 10 incoming messages a second, a 2,000-recipient campaign,
90 seconds. That PC is not a server, so the numbers show where the app was slow, not what
production can carry.

The test found six problems. All are fixed, with tests:

| # | Found | Before | After |
|---|---|---|---|
| 1 | Who gets the new-message alert: two queries **per agent** for each incoming message | 148 queries a message | 35 (3 for any team size) |
| 2 | Real-time events from workers opened a **new Redis connection per event** (11,574 closed sockets after 90 s; a server at 50 msg/s would run out of ports in seconds) | ~23 ms an event | ~7 ms; an alert to 30 agents 80 → 10 ms |
| 3 | Every socket's database calls waited for **one shared thread**; Daphne drops sockets not accepted in 5 s, and the retries made it worse | 30 agents connecting at once: 3.5 s | 0.6 s |
| 4 | Every provider call (SMS, Telegram, webhooks, payments) built a **new TLS certificate store** | ~500 ms a call | 0.1 ms; 1,000 personal SMS: ~8 min → 22–27 s |
| 5 | The daily purge could not delete a closed company that had **campaigns or deals** (PROTECT); deleting a channel used by campaigns gave a server error | purge fails / 500 | purge works / a clear message |
| 6 | Development opened a database connection per call | — | `DB_POOL=True` runs locally like production |

One incoming message (new conversation, alert to 30 agents) now costs **about 110–150 ms
(55 ms CPU, 35 queries)**; it was **0.8–0.9 s**.

Final runs, with no errors:

- Webhooks: median 120–180 ms, p95 460–760 ms, 0 errors at 10 a second.
- Agent pages: median 170–500 ms.
- Campaign: 2,000 personal SMS sent in two one-minute batches (22 s and 27 s of work each)
  **while** the live load ran; the live queues never waited for it.
- Four workers cleared 600 queued incoming messages at **14.6 a second**.
- The PC itself was the limit: CPU 80–97 %, free memory down to 0.3 GB (swapping) in the
  longer runs, so incoming messages queued up and "message reached an agent" grew. That is the
  reason the full-size test must run on a production-sized server.

**Not yet proven:** the full target (200 agents, 50 a second, 10,000 recipients). At ~55 ms of CPU
a message, 50 a second needs about 3 cores for incoming messages alone, so the plan's
4 vCPU / 8 GB server is likely too small for the full load on one machine: plan 8 vCPU, or
PostgreSQL on its own server, and confirm with this test before launch (docs/LAUNCH.md).
