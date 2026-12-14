import uuid

from django.conf import settings
from django.db import models


class Notification(models.Model):
    """In-app notification (the bell). Root users have no company, so company may be empty."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey(
        "companies.Company", null=True, blank=True, on_delete=models.CASCADE, related_name="notifications"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=50, default="info")
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=500, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["user", "read_at"], name="notif_user_unread"),
            models.Index(fields=["user", "-id"], name="notif_user_latest"),
        ]

    def __str__(self) -> str:
        return self.title

    def as_event(self) -> dict:
        return {
            "id": self.pk,
            "public_id": str(self.public_id),
            "kind": self.kind,
            "title": self.title,
            "body": self.body,
            "link": self.link,
            "read": self.read_at is not None,
            "created_at": self.created_at.isoformat(),
        }
