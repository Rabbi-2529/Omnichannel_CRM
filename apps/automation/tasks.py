import datetime as dt
import logging

from celery import shared_task
from django.utils import timezone

log = logging.getLogger(__name__)
WEBHOOK_DELAYS = (30, 300, 1800)


@shared_task(bind=True, max_retries=len(WEBHOOK_DELAYS), ignore_result=True)
def call_webhook(self, rule_id: int, url: str, payload: dict) -> None:
    """POST the rule's JSON, signed with the rule's secret (X-Signature: sha256=<hmac>)."""
    from apps.channels import http

    from . import engine
    from .models import AutomationRule

    rule = AutomationRule.objects.filter(pk=rule_id).first()
    if rule is None:
        return
    try:
        url = engine.check_webhook_url(url)
    except engine.WebhookRefused as exc:
        log.warning("Automation webhook of rule %s refused: %s", rule_id, exc)
        return
    body = engine.webhook_body(payload)
    headers = {
        "Content-Type": "application/json",
        "X-Signature": engine.sign(rule.secret, body),
        "X-Event": payload.get("event", ""),
        "User-Agent": "OmnichannelCRM-Automation/1.0",
    }
    try:
        with http.client(follow_redirects=False) as client:
            response = client.post(url, content=body, headers=headers)
        if response.status_code >= 500 or response.status_code == 429:
            raise RuntimeError(f"HTTP {response.status_code}")
    except Exception as exc:  # noqa: BLE001
        if self.request.retries < len(WEBHOOK_DELAYS):
            raise self.retry(exc=exc, countdown=WEBHOOK_DELAYS[self.request.retries]) from exc
        log.warning("Automation webhook of rule %s failed for good: %s", rule_id, exc)


@shared_task(ignore_result=True)
def run_idle_rules() -> int:
    """'A conversation is quiet for a while' rules, once per quiet spell (every 5 minutes)."""
    from apps.inbox.models import Conversation

    from . import engine
    from .models import AutomationLog, AutomationRule

    now = timezone.now()
    count = 0
    rules = AutomationRule.objects.filter(
        trigger=AutomationRule.Trigger.CONVERSATION_IDLE, is_active=True
    ).select_related("company")
    for rule in rules:
        if not rule.company.has_feature("automation"):
            continue
        since = now - dt.timedelta(minutes=max(1, rule.idle_minutes))
        quiet = (
            Conversation.objects.filter(
                company_id=rule.company_id,
                status__in=[Conversation.Status.OPEN, Conversation.Status.PENDING],
                last_message_at__lte=since,
                last_message_at__gte=since - dt.timedelta(days=7),
            )
            .select_related("channel_account", "contact", "company", "team", "assigned_to")
            .order_by("last_message_at")[:200]
        )
        for conversation in quiet:
            stamp = conversation.last_message_at.isoformat()[:40]
            if AutomationLog.objects.filter(
                rule=rule, object_id=str(conversation.public_id), stamp=stamp
            ).exists():
                continue
            if not engine.matches(
                rule, engine.Context(company=rule.company, trigger=rule.trigger, conversation=conversation)
            ):
                continue
            engine.run(rule.trigger, rule.company, conversation=conversation, rules=[rule], stamp=stamp)
            count += 1
    return count


@shared_task(ignore_result=True)
def auto_resolve_idle() -> int:
    """Resolve conversations where we answered and the customer said nothing for the company's
    "idle hours" (Settings -> Inbox). Every 10 minutes."""
    from apps.companies.models import CompanySettings
    from apps.inbox import services as inbox
    from apps.inbox.models import Conversation, ConversationEvent

    now = timezone.now()
    count = 0
    for company_settings in CompanySettings.objects.filter(idle_resolve_hours__gt=0).select_related(
        "company"
    ):
        cutoff = now - dt.timedelta(hours=company_settings.idle_resolve_hours)
        quiet = Conversation.objects.filter(
            company_id=company_settings.company_id,
            status__in=[Conversation.Status.OPEN, Conversation.Status.PENDING],
            last_message_direction="out",
            last_message_at__lte=cutoff,
        ).order_by("last_message_at")[:500]
        for conversation in quiet:
            if inbox.set_status(conversation, Conversation.Status.RESOLVED, by=None, survey=False):
                inbox.add_event(
                    conversation,
                    ConversationEvent.Kind.AUTOMATION,
                    idle_hours=company_settings.idle_resolve_hours,
                )
                count += 1
    return count
