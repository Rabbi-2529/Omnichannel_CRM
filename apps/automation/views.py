"""/app/automation/: rules, their log, and the menu bot."""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from . import engine
from .forms import MenuBotForm, RuleForm, builder_schema
from .models import AutomationLog, AutomationRule, MenuBot

PERM = "automation.manage"
ACTION_LABELS = {name: spec["label"] for name, spec in engine.ACTIONS.items()}


def _rule(request, rule_id) -> AutomationRule:
    return get_for_company_or_404(AutomationRule, request.company, public_id=rule_id)


@company_required
@feature_required("automation")
@require_perm(PERM)
def rule_list(request):
    rules = list(AutomationRule.objects.for_company(request.company).order_by("trigger", "sort_order", "id"))
    groups = []
    for value, label in AutomationRule.Trigger.choices:
        items = [r for r in rules if r.trigger == value]
        if items:
            groups.append({"trigger": value, "label": label, "rules": items})
    bot = MenuBot.objects.for_company(request.company).first()
    company_settings = request.company.settings
    return render(
        request,
        "automation/list.html",
        {
            "groups": groups,
            "bot": bot,
            "welcome": company_settings.welcome_message,
            "away": company_settings.away_message,
            "idle_hours": company_settings.idle_resolve_hours,
            "action_labels": ACTION_LABELS,
            "can_inbox_settings": request.user.can("settings.company"),
        },
    )


@company_required
@feature_required("automation")
@require_perm(PERM)
def rule_create(request):
    initial = {"trigger": request.GET.get("trigger") or AutomationRule.Trigger.MESSAGE_RECEIVED}
    return _rule_form(request, None, initial)


@company_required
@feature_required("automation")
@require_perm(PERM)
def rule_edit(request, rule_id):
    return _rule_form(request, _rule(request, rule_id), {})


def _rule_form(request, rule, initial):
    form = RuleForm(request.POST or None, company=request.company, instance=rule, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        if rule is None:
            saved.created_by = request.user
            saved.sort_order = (
                AutomationRule.objects.for_company(request.company).filter(trigger=saved.trigger).count()
            )
        saved.save()
        audit.log(
            "automation.rule_updated" if rule else "automation.rule_created",
            request=request,
            obj=saved,
            changes={
                "name": saved.name,
                "trigger": saved.trigger,
                "conditions": saved.conditions,
                "actions": saved.actions,
            },
        )
        messages.success(request, _("The rule is saved."))
        return redirect("app:automation")
    logs = rule.logs.order_by("-created_at")[:20] if rule else []
    return render(
        request,
        "automation/form.html",
        {
            "form": form,
            "rule": rule,
            "title": rule.name if rule else _("New rule"),
            "schema": builder_schema(request.company),
            "logs": logs,
            "action_labels": ACTION_LABELS,
        },
    )


@company_required
@feature_required("automation")
@require_perm(PERM)
@require_POST
def rule_toggle(request, rule_id):
    rule = _rule(request, rule_id)
    rule.is_active = not rule.is_active
    rule.save(update_fields=["is_active", "updated_at"])
    audit.log("automation.rule_toggled", request=request, obj=rule, changes={"active": rule.is_active})
    return redirect("app:automation")


@company_required
@feature_required("automation")
@require_perm(PERM)
@require_POST
def rule_move(request, rule_id):
    rule = _rule(request, rule_id)
    rules = list(
        AutomationRule.objects.for_company(request.company)
        .filter(trigger=rule.trigger)
        .order_by("sort_order", "id")
    )
    index = rules.index(rule)
    target = index - 1 if request.POST.get("direction") == "up" else index + 1
    if 0 <= target < len(rules):
        rules[index], rules[target] = rules[target], rules[index]
        for order, item in enumerate(rules):
            AutomationRule.objects.filter(pk=item.pk).update(sort_order=order)
    return redirect("app:automation")


@company_required
@feature_required("automation")
@require_perm(PERM)
@require_POST
def rule_delete(request, rule_id):
    rule = _rule(request, rule_id)
    audit.log("automation.rule_deleted", request=request, obj=rule, changes={"name": rule.name})
    rule.delete()
    messages.success(request, _("The rule is deleted."))
    return redirect("app:automation")


@company_required
@feature_required("automation")
@require_perm(PERM)
def automation_log(request):
    queryset = AutomationLog.objects.for_company(request.company).select_related("rule")
    if is_datatable_request(request):
        return datatable_response(
            request,
            queryset,
            columns=["created_at", "rule__name", "trigger", "object_type", "result"],
            search=lambda qs, term: qs.filter(rule__name__icontains=term),
            row_template="automation/_log_row.html",
            context={"action_labels": ACTION_LABELS, "trigger_labels": dict(AutomationRule.Trigger.choices)},
            default_order=["-created_at"],
        )
    return render(request, "automation/log.html", {})


@company_required
@feature_required("automation")
@require_perm(PERM)
def menu_bot(request):
    bot = MenuBot.objects.for_company(request.company).first()
    form = MenuBotForm(request.POST or None, company=request.company, instance=bot)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "automation.menu_bot",
            request=request,
            obj=saved,
            changes={"active": saved.is_active, "options": saved.options},
        )
        messages.success(request, _("The menu bot is saved."))
        return redirect("app:automation")
    return render(request, "automation/menu_bot.html", {"form": form, "teams": form.teams})
