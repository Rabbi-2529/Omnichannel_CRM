"""WebSocket URLs.

/ws/app/                every logged-in user (root or company) keeps one socket open
/ws/widget/<key>/       website visitors (the chat widget). The widget page is served from this
                        site inside an iframe, so its socket comes from our own origin too; which
                        websites may show the widget is enforced with CSP frame-ancestors.
"""

from django.urls import path

from apps.channels.consumers import WidgetConsumer
from apps.notifications.consumers import AppConsumer

websocket_urlpatterns = [
    path("ws/app/", AppConsumer.as_asgi()),
    path("ws/widget/<str:key>/", WidgetConsumer.as_asgi()),
]
