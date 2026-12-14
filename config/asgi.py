"""ASGI entry point: HTTP pages and WebSocket (real time) in one server process.

Production: gunicorn config.asgi:application -k uvicorn.workers.UvicornWorker
Development: python manage.py runserver 8100   (Daphne, WebSocket included)
"""

import os

from django.core.asgi import get_asgi_application

from config.env import read_dotenv

read_dotenv()
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

# Django must be set up before Channels code that imports models.
django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import AllowedHostsOriginValidator  # noqa: E402

from config.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": AllowedHostsOriginValidator(AuthMiddlewareStack(URLRouter(websocket_urlpatterns))),
    }
)
