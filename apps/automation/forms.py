import json

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.channels.models import ChannelAccount
from apps.core.forms import TenantModelForm
from apps.crm.models import Contact, Tag
from apps.rbac.models import Team

from . import engine
from .models import AutomationRule, MenuBot

PRIORITIES = [("urgent", _("Urgent")), ("high", _("High")), ("normal", _("Normal")), ("low", _("Low"))]


def _choices(company) -> dict:
    """Value lists of the rule builder, limited to this company."""
    from apps.sales.models import Stage
    from apps.tickets.models import TicketCategory

    channels = ChannelAccount.objects.for_company(company).order_by("type", "name")
    teams = Team.objects.filter(company=company).order_by("name")
    tags = Tag.objects.for_company(company).order_by("name")
    people = User.objects.filter(company=company, status=User.Status.ACTIVE).order_by("full_name")
    stages = (
        Stage.objects.for_company(company)
        .select_related("pipeline")
        .order_by("pipeline__sort_order", "pipeline__name", "sort_order")
    )
    pipelines = []
    for stage in stages:
        if (str(stage.pipeline.public_id), stage.pipeline.name) not in pipelines:
            pipelines.append((str(stage.pipeline.public_id), stage.pipeline.name))
    return {
        "channel_type": [(v, str(label)) for v, label in ChannelAccount.Type.choices],
        "channel": [(str(c.public_id), f"{c.name} · {c.get_type_display()}") for c in channels],
        "business_hours": [
            ("open", str(_("inside business hours"))),
            ("closed", str(_("outside business hours"))),
        ],
        "assigned": [("yes", str(_("yes"))), ("no", str(_("no")))],
        "team": [(str(t.public_id), t.name) for t in teams],
        "priority": [(v, str(label)) for v, label in PRIORITIES],
        "last_message_from": [
            ("customer", str(_("the customer (we did not answer)"))),
            ("agent", str(_("us (the customer did not answer)"))),
        ],
        "contact_tag": [(str(t.public_id), t.name) for t in tags],
        "tag": [(str(t.public_id), t.name) for t in tags],
        "contact_stage": [(v, str(label)) for v, label in Contact.Stage.choices],
        "contact_source": [(v, str(label)) for v, label in Contact.Source.choices],
        "ticket_category": [(str(c.public_id), c.name) for c in TicketCategory.objects.for_company(company)],
        "category": [("", str(_("No category")))]
        + [(str(c.public_id), c.name) for c in TicketCategory.objects.for_company(company)],
        "deal_pipeline": pipelines,
        "deal_stage": [(str(s.public_id), f"{s.pipeline.name} · {s.name}") for s in stages],
        "user": [(str(p.public_id), p.full_name) for p in people],
        "who": [("assignee", str(_("whoever handles it"))), ("managers", str(_("the managers")))]
        + [(str(p.public_id), p.full_name) for p in people],
    }


PARAMS = {
    "user": {"label": _("Person"), "type": "choice"},
    "team": {"label": _("Team"), "type": "choice"},
    "tag": {"label": _("Tag"), "type": "choice"},
    "priority": {"label": _("Priority"), "type": "choice"},
    "category": {"label": _("Category"), "type": "choice", "optional": True},
    "contact_stage": {"label": _("Stage"), "type": "choice"},
    "who": {"label": _("Who"), "type": "choice"},
    "text": {"label": _("Text"), "type": "textarea"},
    "url": {"label": _("Address (https://...)"), "type": "url"},
}


def builder_schema(company) -> dict:
    choices = _choices(company)
    return {
        "triggers": [{"value": v, "label": str(label)} for v, label in AutomationRule.Trigger.choices],
        "fields": {
            name: {
                "label": str(spec["label"]),
                "type": spec["type"],
                "ops": [[v, str(label)] for v, label in spec["ops"]],
                "triggers": sorted(str(t) for t in spec["triggers"]),
                "choices": choices.get(name, []),
            }
            for name, spec in engine.CONDITION_FIELDS.items()
        },
        "actions": {
            name: {
                "label": str(spec["label"]),
                "params": spec["params"],
                "triggers": sorted(str(t) for t in spec["triggers"]),
            }
            for name, spec in engine.ACTIONS.items()
        },
        "params": {
            name: {
                "label": str(spec["label"]),
                "type": spec["type"],
                "optional": spec.get("optional", False),
                "choices": choices.get(name, []),
            }
            for name, spec in PARAMS.items()
        },
    }


class RuleForm(TenantModelForm):
    conditions_json = forms.CharField(required=False, widget=forms.HiddenInput)
    actions_json = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = AutomationRule
        fields = ["name", "trigger", "match", "idle_minutes", "is_active", "stop_after"]
        labels = {
            "name": _("Rule name"),
            "trigger": _("When"),
            "match": _("Run when"),
            "idle_minutes": _("Quiet for (minutes)"),
            "is_active": _("On"),
            "stop_after": _("Stop here: later rules do not run when this one does"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.choices = _choices(self.company)
        if not self.is_bound:
            self.initial["conditions_json"] = json.dumps(self.instance.conditions or [])
            self.initial["actions_json"] = json.dumps(self.instance.actions or [])

    def _builder_values(self, name: str, attr: str) -> list:
        if self.is_bound:
            try:
                data = json.loads(self.data.get(name) or "[]")
            except ValueError:
                data = []
            return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        return list(getattr(self.instance, attr) or [])

    @property
    def builder_conditions(self) -> list:
        return self._builder_values("conditions_json", "conditions")

    @property
    def builder_actions(self) -> list:
        return self._builder_values("actions_json", "actions")

    def _load(self, name) -> list:
        try:
            data = json.loads(self.cleaned_data.get(name) or "[]")
        except ValueError as exc:
            raise forms.ValidationError(_("The rule could not be read. Please try again.")) from exc
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def clean_idle_minutes(self):
        value = self.cleaned_data.get("idle_minutes") or 0
        if (
            self.cleaned_data.get("trigger") == AutomationRule.Trigger.CONVERSATION_IDLE
            and not 5 <= value <= 60 * 24 * 30
        ):
            raise forms.ValidationError(_("Between 5 minutes and 30 days."))
        return value or 60

    def clean(self):
        cleaned = super().clean()
        trigger = cleaned.get("trigger")
        if not trigger:
            return cleaned
        try:
            conditions = self._load("conditions_json")
            actions = self._load("actions_json")
        except forms.ValidationError as exc:
            self.add_error(None, exc)
            return cleaned
        clean_conditions = []
        for item in conditions:
            name, op, value = item.get("field"), item.get("op"), str(item.get("value", "")).strip()
            spec = engine.CONDITION_FIELDS.get(name)
            if spec is None or trigger not in {str(t) for t in spec["triggers"]}:
                self.add_error(None, _("A condition does not fit this “When”. Remove it."))
                continue
            if op not in {v for v, _l in spec["ops"]}:
                self.add_error(None, _("Choose how to compare in every condition."))
                continue
            if spec["type"] == "choice" and value not in {v for v, _l in self.choices.get(name, [])}:
                self.add_error(None, _("Choose a value in every condition."))
                continue
            if spec["type"] == "text" and not value:
                self.add_error(None, _("Type the text to look for in every condition."))
                continue
            if spec["type"] == "number":
                try:
                    float(value)
                except ValueError:
                    self.add_error(None, _("Type a number in every number condition."))
                    continue
            clean_conditions.append({"field": name, "op": op, "value": value[:500]})
        clean_actions = []
        for item in actions:
            kind = item.get("type")
            spec = engine.ACTIONS.get(kind)
            if spec is None or trigger not in {str(t) for t in spec["triggers"]}:
                self.add_error(None, _("An action does not fit this “When”. Remove it."))
                continue
            action = {"type": kind}
            for param in spec["params"]:
                value = str(item.get(param, "")).strip()
                kind_of = PARAMS[param]["type"]
                if kind_of == "choice":
                    allowed = {v for v, _l in self.choices.get(param, [])}
                    if value not in allowed and not (PARAMS[param].get("optional") and not value):
                        self.add_error(
                            None, _("Fill in every action (%(what)s).") % {"what": PARAMS[param]["label"]}
                        )
                        break
                elif kind_of == "url":
                    try:
                        engine.check_webhook_url(value)
                    except engine.WebhookRefused as exc:
                        self.add_error(None, str(exc))
                        break
                elif kind_of == "textarea" and not value and kind == "reply":
                    self.add_error(None, _("Write the reply text."))
                    break
                action[param] = value[:2000]
            else:
                clean_actions.append(action)
        if not clean_actions and not self.errors:
            self.add_error(None, _("Add at least one action."))
        cleaned["conditions"] = clean_conditions
        cleaned["actions"] = clean_actions
        return cleaned

    def save(self, commit=True):
        rule = super().save(commit=False)
        rule.conditions = self.cleaned_data["conditions"]
        rule.actions = self.cleaned_data["actions"]
        if commit:
            rule.save()
        return rule


class MenuBotForm(TenantModelForm):
    options_json = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = MenuBot
        fields = ["is_active", "channels", "greeting", "invalid_reply", "after_choice"]
        labels = {
            "is_active": _("Menu bot on"),
            "channels": _("On these channels"),
            "greeting": _("Greeting (above the menu)"),
            "invalid_reply": _("When the answer is not in the menu"),
            "after_choice": _("After the customer chooses"),
        }
        help_texts = {
            "channels": _("None chosen = every channel except email."),
            "after_choice": _("{option} is the name of what they chose. Empty = say nothing."),
        }
        widgets = {
            "greeting": forms.Textarea(attrs={"rows": 3}),
            "channels": forms.SelectMultiple(attrs={"data-placeholder": _("Every channel except email")}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["channels"].queryset = ChannelAccount.objects.for_company(self.company).exclude(
            type="email"
        )
        self.fields["channels"].required = False
        self.teams = [
            (str(t.public_id), t.name) for t in Team.objects.filter(company=self.company).order_by("name")
        ]
        if not self.is_bound:
            self.initial["options_json"] = json.dumps(self.instance.options or [])

    @property
    def builder_options(self) -> list:
        if self.is_bound:
            try:
                data = json.loads(self.data.get("options_json") or "[]")
            except ValueError:
                data = []
            return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        return list(self.instance.options or [])

    def clean(self):
        cleaned = super().clean()
        try:
            data = json.loads(cleaned.get("options_json") or "[]")
        except ValueError:
            data = []
        teams = {v for v, _l in self.teams}
        options, keys = [], set()
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            key, label, team = (
                str(item.get("key", "")).strip()[:10],
                str(item.get("label", "")).strip()[:80],
                str(item.get("team", "")),
            )
            if not key or not label:
                continue
            if key.casefold() in keys:
                self.add_error(None, _("Each choice needs its own number."))
                continue
            keys.add(key.casefold())
            options.append({"key": key, "label": label, "team": team if team in teams else ""})
        if cleaned.get("is_active") and not options:
            self.add_error(None, _("Add at least one choice, or turn the bot off."))
        cleaned["options"] = options
        return cleaned

    def save(self, commit=True):
        bot = super().save(commit=False)
        bot.options = self.cleaned_data["options"]
        if commit:
            bot.save()
            self.save_m2m()
        return bot
