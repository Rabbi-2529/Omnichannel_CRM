"""Celery app. Start a worker with:

celery -A config worker -l info -Q default,inbound,outbound,campaigns,imports   (Linux)
celery -A config worker -l info -P solo -Q default,inbound,outbound,campaigns,imports   (Windows)
celery -A config beat -l info
"""

import os

from celery import Celery

from config.env import read_dotenv

read_dotenv()
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("omnichannel_crm")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
