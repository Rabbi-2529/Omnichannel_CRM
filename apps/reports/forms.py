import datetime as dt

from django import forms
from django.utils.translation import gettext_lazy as _

from . import services

PERIODS = {
    "today": _("Today"),
    "7d": _("Last 7 days"),
    "30d": _("Last 30 days"),
    "90d": _("Last 90 days"),
    "month": _("This month"),
    "last_month": _("Last month"),
    "year": _("This year"),
    "custom": _("Dates I choose"),
}
DEFAULT_PERIOD = "30d"


def period_dates(period: str, today: dt.date, start=None, end=None) -> tuple[dt.date, dt.date]:
    if period == "today":
        return today, today
    if period in ("7d", "30d", "90d"):
        return today - dt.timedelta(days=int(period[:-1]) - 1), today
    if period == "month":
        return today.replace(day=1), today
    if period == "last_month":
        last = today.replace(day=1) - dt.timedelta(days=1)
        return last.replace(day=1), last
    if period == "year":
        return today.replace(month=1, day=1), today
    # Dates I choose: never after today, never longer than MAX_DAYS
    end = min(end or today, today)
    start = min(start or end - dt.timedelta(days=29), end)
    return max(start, end - dt.timedelta(days=services.MAX_DAYS - 1)), end


class ReportFilterForm(forms.Form):
    """The filter row above every report. Wrong values are ignored (never an error page)."""

    period = forms.ChoiceField(label=_("Period"), choices=list(PERIODS.items()), required=False)
    start = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label=_("To"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    channel = forms.ModelChoiceField(
        label=_("Channel"),
        queryset=None,
        required=False,
        to_field_name="public_id",
        empty_label=_("All channels"),
    )
    team = forms.ModelChoiceField(
        label=_("Team"), queryset=None, required=False, to_field_name="public_id", empty_label=_("All teams")
    )
    agent = forms.ModelChoiceField(
        label=_("Agent"),
        queryset=None,
        required=False,
        to_field_name="public_id",
        empty_label=_("All agents"),
    )

    def __init__(self, data, *, company, user, own_only: bool):
        data = data.copy()
        if data.get("period") not in PERIODS:
            data["period"] = DEFAULT_PERIOD
        super().__init__(data)
        from apps.channels.models import ChannelAccount
        from apps.rbac.models import Team

        self.company = company
        self.own_only = own_only
        self.fields["channel"].queryset = ChannelAccount.objects.for_company(company).order_by("name")
        self.fields["team"].queryset = Team.objects.for_company(company).order_by("name")
        self.fields["agent"].queryset = company.users.order_by("full_name")
        self.fields["agent"].label_from_instance = lambda u: u.full_name or u.email
        self.fields["period"].widget.attrs.update({"x-model": "period"})
        self.user = user
        if own_only:
            del self.fields["agent"]  # an agent who may only see their own numbers
        self.is_valid()  # fills cleaned_data with the values that are right; the rest are ignored

    def value(self, name):
        return getattr(self, "cleaned_data", {}).get(name)

    @property
    def chosen_period(self) -> str:
        return self.value("period") or DEFAULT_PERIOD

    def dates(self) -> tuple[dt.date, dt.date]:
        today = services.local_today(self.company)
        return period_dates(self.chosen_period, today, self.value("start"), self.value("end"))

    def chosen_agent(self):
        return self.user if self.own_only else self.value("agent")

    def where(self, *, channel=True, team=True) -> services.Slice:
        chosen_channel, chosen_team, agent = self.value("channel"), self.value("team"), self.chosen_agent()
        return services.Slice(
            channel_id=chosen_channel.pk if channel and chosen_channel else None,
            team_id=chosen_team.pk if team and chosen_team else None,
            agent_id=agent.pk if agent else None,
        )

    def describe(self) -> list[tuple[str, str]]:
        """(label, value) of the filters in use, for exports."""
        start, end = self.dates()
        found = [(str(_("Period")), f"{start:%d %b %Y} – {end:%d %b %Y}")]
        for name in ("channel", "team"):
            if self.value(name):
                found.append((str(self.fields[name].label), self.value(name).name))
        agent = self.chosen_agent()
        if agent:
            found.append((str(_("Agent")), agent.full_name or agent.email))
        return found
