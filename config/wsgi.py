"""WSGI entry point (HTTP only, no WebSocket). The normal server is ASGI: see config/asgi.py."""

import os

from django.core.wsgi import get_wsgi_application

from config.env import read_dotenv

read_dotenv()
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

application = get_wsgi_application()
