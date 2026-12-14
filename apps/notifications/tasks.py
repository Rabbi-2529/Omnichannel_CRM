from celery import shared_task

from apps.core.presence import get_presence
from apps.core.realtime import ROOT_GROUP, company_group, push


@shared_task(ignore_result=True)
def presence_sweep() -> int:
    """Every 30 s (Celery beat): users whose browser vanished without closing the socket
    (crash, lost network) are shown offline to their colleagues."""
    offline = get_presence().sweep()
    for scope, user_id in offline:
        group = ROOT_GROUP if scope == "root" else company_group(int(scope.split(":", 1)[1]))
        push(group, "presence.changed", {"user_id": user_id, "online": False}, on_commit=False)
    return len(offline)
