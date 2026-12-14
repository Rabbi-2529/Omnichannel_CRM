"""Notifications: saved in the database, pushed to every open tab of the user in real time."""

from django.db.models import Max
from django.utils import timezone

from apps.core.realtime import push_to_user

from .models import Notification


def notify(user, *, title: str, body: str = "", link: str = "", kind: str = "info") -> Notification:
    notification = Notification.objects.create(
        user=user, company_id=user.company_id, title=title[:200], body=body, link=link, kind=kind
    )
    push_to_user(
        user.pk,
        "notification.new",
        {**notification.as_event(), "unread_count": unread_count(user)},
    )
    return notification


def unread_count(user) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def last_notification_id(user) -> int:
    return Notification.objects.filter(user=user).aggregate(last=Max("id"))["last"] or 0


def since(user, after_id: int, limit: int = 50) -> list[dict]:
    """Notifications a reconnecting tab missed (oldest first)."""
    rows = Notification.objects.filter(user=user, id__gt=after_id).order_by("id")[:limit]
    return [n.as_event() for n in rows]


def mark_read(user, notification: Notification) -> None:
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])
        _push_count(user)


def mark_all_read(user) -> int:
    updated = Notification.objects.filter(user=user, read_at__isnull=True).update(read_at=timezone.now())
    if updated:
        _push_count(user)
    return updated


def _push_count(user) -> None:
    """Other tabs of the same user update their bell at once."""
    push_to_user(user.pk, "notification.read", {"unread_count": unread_count(user)})
