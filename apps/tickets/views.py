"""/app/tickets/, Settings -> Helpdesk, and the public rating page /csat/<token>/."""

import datetime as dt
import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Avg, Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.ratelimit import limit_failures
from apps.core.realtime import push_to_company
from apps.core.shortcuts import get_for_company_or_404
from apps.crm import services as crm_services
from apps.crm.forms import ActivityForm
from apps.crm.models import Activity, Contact
from apps.rbac.decorators import require_perm
from apps.rbac.models import Team

from . import services
from .forms import (
    CategoryForm,
    CsatAnswerForm,
    HelpdeskSettingsForm,
    SlaPolicyForm,
    TicketDetailsForm,
    TicketForm,
)
from .models import CsatSurvey, SlaPolicy, Ticket, TicketCategory

SEE = "tickets.view_own"
ACTIVE = [Ticket.Status.OPEN, Ticket.Status.PENDING]


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _ticket(request, ticket_id) -> Ticket:
    visible = services.visible_tickets(request.user, request.company).select_related(
        "contact",
        "conversation__channel_account",
        "category",
        "assigned_to",
        "team",
        "sla_policy",
        "company__settings",
    )
    return get_for_company_or_404(visible, request.company, public_id=ticket_id)


def _wants_json(request) -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _filter_tickets(queryset, params, user):
    view = params.get("view") or "mine"
    if view == "mine":
        queryset = queryset.filter(assigned_to=user)
    elif view == "unassigned":
        queryset = queryset.filter(assigned_to__isnull=True)
    status = params.get("status") or "open"
    if status == "open":
        queryset = queryset.filter(status__in=ACTIVE)
    elif status == "pending":
        queryset = queryset.filter(status=Ticket.Status.PENDING)
    elif status == "breached":
        queryset = queryset.filter(status__in=ACTIVE).filter(
            Q(first_response_breached=True) | Q(resolve_breached=True)
        )
    elif status == "solved":
        queryset = queryset.filter(status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED])
    priority = params.get("priority")
    if priority in Ticket.Priority.values:
        queryset = queryset.filter(priority=priority)
    category = params.get("category")
    if category and _is_uuid(category):
        queryset = queryset.filter(category__public_id=category)
    team = params.get("team")
    if team and _is_uuid(team):
        queryset = queryset.filter(team__public_id=team)
    person = params.get("person")
    if person and _is_uuid(person) and user.can("tickets.view_all"):
        queryset = queryset.filter(assigned_to__public_id=person)
    return queryset


TICKET_COLUMNS = [
    "number",
    "subject",
    "contact__full_name",
    "priority",
    "status",
    "assigned_to__full_name",
    "resolve_due",
    None,
]


def _search(queryset, term: str):
    query = Q(subject__icontains=term) | Q(contact__full_name__icontains=term)
    digits = "".join(ch for ch in term if ch.isdigit())
    if digits:
        query |= Q(number=int(digits[:9]))
    return queryset.filter(query)


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
def ticket_list(request):
    visible = services.visible_tickets(request.user, request.company)
    if is_datatable_request(request):
        return datatable_response(
            request,
            visible.select_related("contact", "assigned_to", "category", "company__settings"),
            columns=TICKET_COLUMNS,
            search=_search,
            filters=lambda qs, params: _filter_tickets(qs, params, request.user),
            row_template="tickets/_row.html",
            default_order=["-number"],
        )
    active = visible.filter(status__in=ACTIVE)
    mine = active.filter(assigned_to=request.user)
    return render(
        request,
        "tickets/list.html",
        {
            "filters": {
                k: request.GET.get(k, "")
                for k in ("view", "status", "priority", "category", "team", "person", "q")
            },
            "counts": {
                "mine": mine.count(),
                "unassigned": active.filter(assigned_to__isnull=True).count(),
                "breached": active.filter(Q(first_response_breached=True) | Q(resolve_breached=True)).count(),
                "csat": CsatSurvey.objects.for_company(request.company)
                .filter(answered_at__gte=timezone.now() - dt.timedelta(days=30))
                .aggregate(avg=Avg("rating"), n=Count("id")),
            },
            "views": [("mine", _("Mine")), ("unassigned", _("Nobody's")), ("all", _("All I can see"))],
            "status_tabs": [
                ("open", _("Open")),
                ("pending", _("Waiting")),
                ("breached", _("SLA missed")),
                ("solved", _("Solved")),
                ("any", _("Any")),
            ],
            "priorities": Ticket.Priority.choices,
            "categories": TicketCategory.objects.for_company(request.company),
            "teams": Team.objects.filter(company=request.company).order_by("name"),
            "people": User.objects.filter(company=request.company, status=User.Status.ACTIVE).order_by(
                "full_name"
            )
            if request.user.can("tickets.view_all")
            else [],
        },
    )


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
def ticket_create(request):
    initial = {"assigned_to": request.user}
    if _is_uuid(request.GET.get("contact", "")):
        contact = (
            Contact.objects.for_company(request.company)
            .alive()
            .filter(public_id=request.GET["contact"])
            .first()
        )
        if contact:
            initial["contact"] = contact
    form = TicketForm(request.POST or None, company=request.company, initial=initial)
    if request.method == "POST" and form.is_valid():
        ticket = services.create_ticket(request.company, data=form.cleaned_data, by=request.user)
        messages.success(request, _("Ticket %(code)s is created.") % {"code": ticket.code})
        return redirect("app:ticket_detail", ticket_id=ticket.public_id)
    return render(request, "tickets/form.html", {"form": form, "title": _("New ticket")})


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
def ticket_detail(request, ticket_id):
    ticket = _ticket(request, ticket_id)
    activities = (
        Activity.objects.for_company(request.company)
        .filter(ticket=ticket)
        .select_related("user", "task", "contact")[:100]
    )
    thread = []
    conversation = ticket.conversation
    if conversation is not None:
        from apps.inbox.services import can_see as can_see_conversation

        if can_see_conversation(request.user, conversation):
            thread = list(
                conversation.messages.exclude(kind="note").select_related("sender_user").order_by("-id")[:8]
            )[::-1]
        else:
            conversation = None
    return render(
        request,
        "tickets/detail.html",
        {
            "ticket": ticket,
            "activities": activities,
            "activity_form": ActivityForm(),
            "conversation": conversation,
            "thread": thread,
            "statuses": Ticket.Status.choices,
            "priorities": Ticket.Priority.choices,
            "categories": TicketCategory.objects.for_company(request.company).filter(
                Q(is_active=True) | Q(pk=ticket.category_id)
            ),
            "teams": Team.objects.filter(company=request.company).order_by("name"),
            "people": User.objects.filter(company=request.company, status=User.Status.ACTIVE).order_by(
                "full_name"
            ),
            "can_assign_others": request.user.can("tickets.view_all"),
            "surveys": ticket.surveys.order_by("-created_at")[:3],
            "sla_rows": [
                (
                    "first",
                    _("First answer"),
                    ticket.first_response_due,
                    ticket.first_response_at,
                    ticket.sla_state("first"),
                ),
                ("resolve", _("Solved"), ticket.resolve_due, ticket.resolved_at, ticket.sla_state("resolve")),
            ],
        },
    )


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
def ticket_edit(request, ticket_id):
    ticket = _ticket(request, ticket_id)
    form = TicketDetailsForm(request.POST or None, company=request.company, instance=ticket)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        ticket.refresh_from_db()
        services.update_details(
            ticket,
            subject=data["subject"],
            description=data["description"],
            contact=data["contact"],
            by=request.user,
        )
        messages.success(request, _("The ticket is saved."))
        return redirect("app:ticket_detail", ticket_id=ticket.public_id)
    return render(
        request,
        "tickets/form.html",
        {"form": form, "title": f"{ticket.code} · {ticket.subject}", "ticket": ticket},
    )


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
@require_POST
def ticket_update(request, ticket_id):
    """One field from the ticket page: status, priority, category, assignee or team."""
    ticket = _ticket(request, ticket_id)
    field, value = request.POST.get("field"), request.POST.get("value", "")
    by = request.user
    if field == "status":
        services.set_status(ticket, value, by=by)
    elif field == "priority":
        services.set_priority(ticket, value, by=by)
    elif field == "category":
        category = (
            TicketCategory.objects.for_company(request.company).filter(public_id=value).first()
            if _is_uuid(value)
            else None
        )
        services.set_category(ticket, category, by=by)
    elif field == "assigned_to":
        person = (
            User.objects.filter(company=request.company, status=User.Status.ACTIVE, public_id=value).first()
            if _is_uuid(value)
            else None
        )
        mine = person is not None and person.pk == by.pk
        if not (mine or by.can("tickets.view_all")):
            raise PermissionDenied  # agents take tickets; giving them to others needs "see all tickets"
        services.assign(ticket, person, by=by)
    elif field == "team":
        team = (
            Team.objects.filter(company=request.company, public_id=value).first() if _is_uuid(value) else None
        )
        services.set_team(ticket, team, by=by)
    else:
        return JsonResponse({"ok": False}, status=400)
    if _wants_json(request):
        return JsonResponse({"ok": True})
    return redirect("app:ticket_detail", ticket_id=ticket.public_id)


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
@require_POST
def ticket_activity_add(request, ticket_id):
    ticket = _ticket(request, ticket_id)
    form = ActivityForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        extra = {}
        if data["kind"] == Activity.Kind.CALL:
            extra = {"direction": data.get("direction") or "out", "minutes": data.get("minutes")}
        elif data["kind"] == Activity.Kind.MEETING and data.get("minutes"):
            extra = {"minutes": data["minutes"]}
        crm_services.add_activity(
            request.company,
            kind=data["kind"],
            body=data["body"],
            contact=ticket.contact,
            ticket=ticket,
            user=request.user,
            data=extra,
            happened_at=data["happened_at"],
        )
        if data["kind"] in (Activity.Kind.CALL, Activity.Kind.MEETING):
            services.first_response(ticket, at=data["happened_at"])  # talking to them answers them
        if request.headers.get("HX-Request"):
            return HttpResponse(status=204)
        messages.success(request, _("Added to the timeline."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:ticket_detail", ticket_id=ticket.public_id)


@company_required
@feature_required("helpdesk")
@require_perm("tickets.view_all")
@require_POST
def ticket_delete(request, ticket_id):
    ticket = _ticket(request, ticket_id)
    services.delete_ticket(ticket, by=request.user, request=request)
    messages.success(request, _("The ticket is deleted."))
    return redirect("app:tickets")


@company_required
@feature_required("helpdesk")
@require_perm(SEE)
@require_POST
def ticket_from_conversation(request, conversation_id):
    from apps.inbox.services import get_visible_or_404

    conversation = get_visible_or_404(request.user, request.company, conversation_id)
    ticket = services.ticket_from_conversation(conversation, by=request.user)
    url = reverse("app:ticket_detail", args=[ticket.public_id])
    if _wants_json(request):
        return JsonResponse({"ok": True, "url": url, "code": ticket.code})
    messages.success(request, _("Ticket %(code)s is created.") % {"code": ticket.code})
    return redirect(url)


# --- Settings -------------------------------------------------------------------------------------
def _settings_changed(request) -> None:
    push_to_company(request.company.pk, "tickets.settings", {})


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
def helpdesk_settings(request):
    company_settings = request.company.settings
    form = HelpdeskSettingsForm(request.POST or None, instance=company_settings)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log(
            "company.helpdesk_settings", request=request, obj=request.company, changes=form.cleaned_data
        )
        _settings_changed(request)
        messages.success(request, _("Helpdesk settings are saved."))
        return redirect("app:settings_helpdesk")
    services.default_policy(request.company)
    counts = dict(
        Ticket.objects.for_company(request.company).values_list("category").annotate(n=Count("id")).order_by()
    )
    categories = list(
        TicketCategory.objects.for_company(request.company).select_related("team", "sla_policy")
    )
    for category in categories:
        category.ticket_count = counts.get(category.pk, 0)
    policies = list(SlaPolicy.objects.for_company(request.company).order_by("-is_default", "name"))
    for policy in policies:
        policy.summary = [
            {
                "label": label,
                "first": _short_minutes(policy.minutes(value, "first")),
                "resolve": _short_minutes(policy.minutes(value, "resolve")),
            }
            for value, label in Ticket.Priority.choices
        ]
    return render_settings(
        request,
        "tickets/settings/helpdesk.html",
        {
            "form": form,
            "categories": categories,
            "policies": policies,
            "hours_url": reverse("app:settings_hours"),
        },
    )


def _short_minutes(minutes: int) -> str:
    """90 -> "1h 30m"; 0 -> "—"."""
    if not minutes:
        return "—"
    days, rest = divmod(minutes, 60 * 24)
    hours, mins = divmod(rest, 60)
    parts = [f"{days}d" if days else "", f"{hours}h" if hours else "", f"{mins}m" if mins else ""]
    return " ".join(part for part in parts if part)


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
def category_create(request):
    return _category_form(request, None)


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
def category_edit(request, category_id):
    return _category_form(
        request, get_for_company_or_404(TicketCategory, request.company, public_id=category_id)
    )


def _category_form(request, category):
    form = CategoryForm(request.POST or None, company=request.company, instance=category)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "ticket_category.updated" if category else "ticket_category.created",
            request=request,
            obj=saved,
            changes={"name": saved.name},
        )
        _settings_changed(request)
        messages.success(request, _("The category is saved."))
        return redirect("app:settings_helpdesk")
    return render_settings(
        request,
        "tickets/settings/category_form.html",
        {"form": form, "category": category, "title": category.name if category else _("New category")},
    )


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
@require_POST
def category_delete(request, category_id):
    category = get_for_company_or_404(TicketCategory, request.company, public_id=category_id)
    audit.log("ticket_category.deleted", request=request, obj=category, changes={"name": category.name})
    category.delete()  # its tickets keep going without a category
    _settings_changed(request)
    messages.success(request, _("The category is deleted."))
    return redirect("app:settings_helpdesk")


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
def sla_create(request):
    return _sla_form(request, None)


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
def sla_edit(request, policy_id):
    return _sla_form(request, get_for_company_or_404(SlaPolicy, request.company, public_id=policy_id))


def _sla_form(request, policy):
    form = SlaPolicyForm(request.POST or None, company=request.company, instance=policy)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        if saved.is_default:
            SlaPolicy.objects.for_company(request.company).exclude(pk=saved.pk).update(is_default=False)
        elif not SlaPolicy.objects.for_company(request.company).filter(is_default=True).exists():
            SlaPolicy.objects.filter(pk=saved.pk).update(is_default=True)
        audit.log(
            "sla_policy.updated" if policy else "sla_policy.created",
            request=request,
            obj=saved,
            changes={"name": saved.name, "targets": saved.targets},
        )
        _settings_changed(request)
        messages.success(
            request, _("The SLA policy is saved. New tickets use it; open tickets keep their due times.")
        )
        return redirect("app:settings_helpdesk")
    return render_settings(
        request,
        "tickets/settings/sla_form.html",
        {"form": form, "policy": policy, "title": policy.name if policy else _("New SLA policy")},
    )


@company_required
@feature_required("helpdesk")
@require_perm("settings.helpdesk")
@require_POST
def sla_delete(request, policy_id):
    policy = get_for_company_or_404(SlaPolicy, request.company, public_id=policy_id)
    if policy.is_default:
        messages.error(request, _("Make another policy the default first."))
        return redirect("app:settings_helpdesk")
    audit.log("sla_policy.deleted", request=request, obj=policy, changes={"name": policy.name})
    policy.delete()
    _settings_changed(request)
    messages.success(request, _("The SLA policy is deleted."))
    return redirect("app:settings_helpdesk")


# --- Public rating page ---------------------------------------------------------------------------
@limit_failures("csat")
def csat(request, token):
    """The customer's rating page. Choosing a number in an email only fills the form; the rating
    is saved when they press the button (mail scanners open links, they do not post forms)."""
    survey = (
        CsatSurvey.objects.select_related("company", "ticket", "contact", "agent").filter(token=token).first()
    )
    if survey is None or survey.company.status not in (
        survey.company.Status.ACTIVE,
        survey.company.Status.TRIAL,
    ):
        raise Http404
    preset = request.GET.get("r", "")
    form = CsatAnswerForm(
        request.POST or None,
        initial={
            "rating": int(preset) if preset in {"1", "2", "3", "4", "5"} else survey.rating,
            "comment": survey.comment,
        },
    )
    if request.method == "POST" and form.is_valid():
        services.answer_survey(
            survey, rating=form.cleaned_data["rating"], comment=form.cleaned_data["comment"]
        )
        return redirect(f"{reverse('public:csat', args=[token])}?thanks=1")
    return render(
        request,
        "tickets/csat.html",
        {
            "survey": survey,
            "company": survey.company,
            "form": form,
            "thanks": request.GET.get("thanks") == "1" and survey.rating,
        },
    )
