from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class DailyStat(models.Model):
    """Counts of one company for one day (in the company's time zone) and one slice:
    channel x agent x team. Written only by services.rollup(); read by the reports.
    Empty slices are not stored. See services.py for which agent and team each number belongs to."""

    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="+")
    date = models.DateField()
    channel_account = models.ForeignKey(
        "crm_channels.ChannelAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    team = models.ForeignKey("rbac.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # Conversations
    conversations_new = models.PositiveIntegerField(default=0)
    conversations_resolved = models.PositiveIntegerField(default=0)
    resolution_seconds = models.BigIntegerField(default=0)
    first_responses = models.PositiveIntegerField(default=0)
    first_response_seconds = models.BigIntegerField(default=0)
    messages_in = models.PositiveIntegerField(default=0)
    messages_out = models.PositiveIntegerField(default=0, help_text="Written by agents")
    messages_auto = models.PositiveIntegerField(default=0, help_text="Bot and automatic messages")
    # Tickets and SLA (SLA counted on the day the ticket was resolved)
    tickets_new = models.PositiveIntegerField(default=0)
    tickets_resolved = models.PositiveIntegerField(default=0)
    ticket_resolution_seconds = models.BigIntegerField(default=0)
    sla_tickets = models.PositiveIntegerField(default=0)
    sla_breached = models.PositiveIntegerField(default=0)
    sla_first_breached = models.PositiveIntegerField(default=0)
    sla_resolve_breached = models.PositiveIntegerField(default=0)
    # Satisfaction (CSAT)
    csat_sent = models.PositiveIntegerField(default=0)
    csat_answers = models.PositiveIntegerField(default=0)
    csat_score_sum = models.PositiveIntegerField(default=0)
    csat_good = models.PositiveIntegerField(default=0, help_text="Rated 4 or 5")
    # Deals
    deals_new = models.PositiveIntegerField(default=0)
    deals_won = models.PositiveIntegerField(default=0)
    deals_won_value = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    deals_lost = models.PositiveIntegerField(default=0)
    # Campaigns
    campaign_sent = models.PositiveIntegerField(default=0)
    campaign_delivered = models.PositiveIntegerField(default=0)
    campaign_failed = models.PositiveIntegerField(default=0)
    campaign_replied = models.PositiveIntegerField(default=0)
    campaign_opted_out = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["company", "date"], name="dailystat_company_date")]

    def __str__(self) -> str:
        return f"{self.company_id} {self.date}"


class StatDay(models.Model):
    """A day of a company that rollup() has counted, and when (a day counted before it ended is
    counted again)."""

    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="+")
    date = models.DateField()
    computed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "date"], name="statday_company_date")]

    def __str__(self) -> str:
        return f"{self.company_id} {self.date}"
