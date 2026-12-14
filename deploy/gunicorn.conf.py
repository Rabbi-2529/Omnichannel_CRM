"""Gunicorn for the CRM: HTTP and WebSocket through Uvicorn workers (ASGI).

    gunicorn config.asgi:application -c deploy/gunicorn.conf.py      (deploy/systemd/crm-web.service)

Settings come from the environment (/etc/crm/crm.env) so the file stays the same on every server.
"""

import multiprocessing
import os

bind = os.environ.get("WEB_BIND", "127.0.0.1:8000")  # only Nginx talks to it
worker_class = "uvicorn_worker.UvicornWorker"
# One worker per CPU core. Each keeps its own database pool (DB_POOL_MAX), so workers x DB_POOL_MAX
# plus the Celery workers must stay under PostgreSQL's max_connections.
workers = int(os.environ.get("WEB_WORKERS", multiprocessing.cpu_count()))

# Uvicorn workers answer Gunicorn's heartbeat while requests run, so this is not a request time
# limit. WebSockets stay open for hours; on a restart they get graceful_timeout to close, and the
# browser reconnects and asks for what it missed.
timeout = 60
graceful_timeout = 30
keepalive = 5
# No max_requests: restarting a worker drops all its WebSockets at once.

# Nginx on this machine sets X-Forwarded-For / X-Forwarded-Proto; the app reads the client IP with
# PROXY_COUNT=1 (apps/core/utils.py).
forwarded_allow_ips = "127.0.0.1"
proxy_allow_ips = "127.0.0.1"

accesslog = None  # Nginx keeps the access log
errorlog = "-"  # journald
loglevel = os.environ.get("WEB_LOG_LEVEL", "info")
