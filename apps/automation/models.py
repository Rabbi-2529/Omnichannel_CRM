"""Automation rules (when -> if -> then), their run log, and the simple menu bot."""

import secrets

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantModel


def new_secret() -> str:
    return secrets.token_hex(20)


class AutomationRule(TenantModel):
    class Trigger(models.TextChoices):
        MESSAGE_RECEIVED = "message_received", _("A customer sends a message")
        CONVERSATION_CREATED = "conversation_created", _("A new conversation starts")
        CONVERSATION_IDLE = "conversation_idle", _("A conversation is quiet for a while")
        TICKET_CREATED = "ticket_created", _("A ticket is created")
        DEAL_STAGE_CHANGED = "deal_stage_changed", _("A deal moves to another stage")
        CONTACT_CREATED = "contact_created", _("A contact is added")

    class Match(models.TextChoices):
        ALL = "all", _("All conditions")
        ANY = "any", _("Any condition")

    name = models.CharField(max_length=150)
    trigger = models.CharField(max_length=30, choices=Trigger.choices)
    match = models.CharField(max_length=3, choices=Match.choices, default=Match.ALL)
    conditions = models.JSONField(default=list, blank=True)
    actions = models.JSONField(default=list, blank=True)
    idle_minutes = models.PositiveIntegerField(default=60, help_text="Only for the 'quiet' trigger")
    is_active = models.BooleanField(default=True)
    stop_after = models.BooleanField(default=False, help_text="Do not run later rules after this one")
    sort_order = models.PositiveIntegerField(default=0)
    secret = models.CharField(max_length=64, default=new_secret, help_text="Signs webhook calls")
    run_count = models.PositiveIntegerField(default=0)
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["sort_order", "id"]
        indexes = [models.Index(fields=["company", "trigger", "is_active"], name="rule_trigger")]

    def __str__(self) -> str:
        return self.name


class AutomationLog(TenantModel):
    class Result(models.TextChoices):
        DONE = "done", _("Done")
        PARTLY = "partly", _("Partly done")
        FAILED = "failed", _("Failed")

    rule = models.ForeignKey(AutomationRule, null=True, on_delete=models.SET_NULL, related_name="logs")
    trigger = models.CharField(max_length=30)
    object_type = models.CharField(max_length=20)
    object_id = models.CharField(max_length=64)
    stamp = models.CharField(max_length=40, blank=True, help_text="Runs once per stamp (idle rules)")
    result = models.CharField(max_length=10, choices=Result.choices, default=Result.DONE)
    detail = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["rule", "object_id", "stamp"], name="automation_log_once")]

    def __str__(self) -> str:
        return f"{self.trigger} {self.object_type}:{self.object_id} {self.result}"


class MenuBot(TenantModel):
    """Answers the first message of a new conversation with a numbered menu and sends the
    conversation to the team the customer picks ("1 for sales, 2 for support")."""

    is_active = models.BooleanField(default=False)
    channels = models.ManyToManyField("crm_channels.ChannelAccount", blank=True, related_name="+")
    greeting = models.TextField(blank=True)
    options = models.JSONField(default=list, blank=True, help_text='[{"key": "1", "label": "", "team": id}]')
    invalid_reply = models.CharField(max_length=300, blank=True)
    after_choice = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company"], name="uniq_menu_bot")]

    def __str__(self) -> str:
        return f"Menu bot of {self.company_id}"
