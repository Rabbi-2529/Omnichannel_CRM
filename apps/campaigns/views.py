"""/app/campaigns/ and the public unsubscribe page /u/<id>/."""

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.channels.adapters.sms import sms_parts
from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.ratelimit import limit_failures
from apps.core.shortcuts import get_for_company_or_404
from apps.crm.models import Contact
from apps.rbac.decorators import require_perm

from . import services
from .forms import CampaignForm, LaunchForm, TestSendForm
from .models import Campaign, CampaignRecipient, OptOut, from_short_id

SEE = "campaigns.create"


def _campaign(request, campaign_id) -> Campaign:
    queryset = Campaign.objects.select_related("channel_account", "segment", "tag", "template", "created_by")
    return get_for_company_or_404(queryset, request.company, public_id=campaign_id)


@company_required
@feature_required("campaigns")
@require_perm(SEE)
def campaign_list(request):
    campaigns = (
        Campaign.objects.for_company(request.company)
        .select_related("channel_account", "created_by")
        .order_by("-created_at")
    )
    return render(
        request,
        "campaigns/list.html",
        {"campaigns": campaigns, "has_channels": services.campaign_channels(request.company).exists()},
    )


@company_required
@feature_required("campaigns")
@require_perm(SEE)
def campaign_create(request):
    if not services.campaign_channels(request.company).exists():
        messages.error(request, _("Connect an SMS, WhatsApp or email channel first (Settings -> Channels)."))
        return redirect("app:campaigns")
    form = CampaignForm(request.POST or None, company=request.company, user=request.user)
    if request.method == "POST" and form.is_valid():
        campaign = form.save(commit=False)
        campaign.created_by = request.user
        campaign.save()
        audit.log("campaign.created", request=request, obj=campaign, changes={"name": campaign.name})
        services.campaigns_changed(campaign)
        messages.success(request, _("The campaign is saved as a draft. Check the preview, then send it."))
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    return render(request, "campaigns/form.html", _form_context(request, form, _("New campaign")))


@company_required
@feature_required("campaigns")
@require_perm(SEE)
def campaign_edit(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    if not campaign.is_editable:
        messages.error(request, _("A started campaign cannot be changed. Copy it to send a new one."))
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    form = CampaignForm(request.POST or None, company=request.company, user=request.user, instance=campaign)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log("campaign.updated", request=request, obj=campaign, changes={"name": campaign.name})
        services.campaigns_changed(campaign)
        messages.success(request, _("The campaign is saved."))
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    return render(
        request, "campaigns/form.html", _form_context(request, form, campaign.name, campaign=campaign)
    )


def _form_context(request, form, title, **extra) -> dict:
    types = {str(c.pk): c.type for c in services.campaign_channels(request.company)}
    return {"form": form, "title": title, "channel_types": types, **extra}


@company_required
@feature_required("campaigns")
@require_perm(SEE)
def campaign_detail(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    context = {"campaign": campaign, "statuses": CampaignRecipient.Status.choices}
    if campaign.is_editable:
        sample = services.audience(campaign).order_by("pk").first()
        preview = ""
        email_html = ""
        if campaign.channel_type == "email":
            preview, email_html = services.render_email(campaign, sample, None)
        elif campaign.channel_type == "sms":
            preview = services.render_text(campaign, sample)
        elif campaign.template_id:
            preview = campaign.template.render(services.render_variables(campaign, sample))
        context.update(
            estimate=services.estimate(campaign),
            sample=sample,
            preview=preview,
            email_html=email_html,
            template_values=services.render_variables(campaign, sample) if campaign.template_id else [],
            parts=sms_parts(preview) if campaign.channel_type == "sms" else None,
            launch_form=LaunchForm(initial={"scheduled_at": campaign.scheduled_at}),
            test_form=TestSendForm(initial={"address": _default_test_address(request, campaign)}),
            problem=_problem(campaign),
        )
    return render(request, "campaigns/detail.html", context)


def _problem(campaign) -> str:
    try:
        services.check_ready(campaign)
    except services.CampaignError as exc:
        return str(exc)
    return ""


def _default_test_address(request, campaign) -> str:
    user = request.user
    if campaign.channel_type == "email":
        return user.email
    return getattr(user, "phone", "") or ""


@company_required
@feature_required("campaigns")
@require_perm(SEE)
def campaign_recipients(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    if not is_datatable_request(request):
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)

    def filters(queryset, params):
        status = params.get("status") or ""
        if status == "replied":
            return queryset.filter(replied_at__isnull=False)
        if status in CampaignRecipient.Status.values:
            return queryset.filter(status=status)
        return queryset

    return datatable_response(
        request,
        campaign.recipients.select_related("contact"),
        columns=["contact__full_name", "address", "status", "sent_at", "replied_at"],
        search=lambda qs, term: qs.filter(Q(contact__full_name__icontains=term) | Q(address__icontains=term)),
        filters=filters,
        row_template="campaigns/_recipient_row.html",
        default_order=["id"],
    )


@company_required
@feature_required("campaigns")
@require_perm("campaigns.send")
@require_POST
def campaign_launch(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    form = LaunchForm(request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    at = form.cleaned_data["scheduled_at"] if form.cleaned_data["when"] == "later" else None
    try:
        services.launch(campaign, by=request.user, at=at)
    except services.CampaignError as exc:
        messages.error(request, str(exc))
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    audit.log(
        "campaign.scheduled" if at else "campaign.started",
        request=request,
        obj=campaign,
        changes={"name": campaign.name, "at": at.isoformat() if at else "now"},
    )
    if at:
        messages.success(request, _("The campaign is scheduled."))
    else:
        messages.success(request, _("The campaign is on its way. This page shows the progress live."))
    return redirect("app:campaign_detail", campaign_id=campaign.public_id)


@company_required
@feature_required("campaigns")
@require_perm("campaigns.send")
@require_POST
def campaign_action(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    action = request.POST.get("action")
    try:
        if action == "pause" and services.pause(campaign):
            messages.success(request, _("The campaign is paused."))
        elif action == "resume" and services.resume(campaign):
            messages.success(request, _("The campaign goes on."))
        elif action == "cancel" and services.cancel(campaign):
            messages.success(request, _("The campaign is cancelled. Nothing more is sent."))
        elif action == "unschedule":
            services.unschedule(campaign)
            messages.success(request, _("The campaign is a draft again."))
    except services.CampaignError as exc:
        messages.error(request, str(exc))
    audit.log(f"campaign.{action}", request=request, obj=campaign, changes={"name": campaign.name})
    return redirect("app:campaign_detail", campaign_id=campaign.public_id)


@company_required
@feature_required("campaigns")
@require_perm(SEE)
@require_POST
def campaign_test(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    form = TestSendForm(request.POST)
    if form.is_valid():
        try:
            error = services.test_send(campaign, form.cleaned_data["address"], by=request.user)
        except services.CampaignError as exc:
            error = str(exc)
        if error:
            messages.error(request, _("The test was not sent: %(error)s") % {"error": error})
        else:
            messages.success(
                request, _("The test is sent to %(address)s.") % {"address": form.cleaned_data["address"]}
            )
    return redirect("app:campaign_detail", campaign_id=campaign.public_id)


@company_required
@feature_required("campaigns")
@require_perm(SEE)
@require_POST
def campaign_copy(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    copy = Campaign.objects.create(
        company=request.company,
        name=_("Copy of %(name)s") % {"name": campaign.name},
        channel_account=campaign.channel_account,
        audience=campaign.audience,
        segment=campaign.segment,
        tag=campaign.tag,
        subject=campaign.subject,
        body=campaign.body,
        template=campaign.template,
        template_variables=campaign.template_variables,
        add_optout_link=campaign.add_optout_link,
        rate_per_minute=campaign.rate_per_minute,
        created_by=request.user,
    )
    services.campaigns_changed(copy)
    messages.success(request, _("A copy is ready to change and send."))
    return redirect("app:campaign_edit", campaign_id=copy.public_id)


@company_required
@feature_required("campaigns")
@require_perm(SEE)
@require_POST
def campaign_delete(request, campaign_id):
    campaign = _campaign(request, campaign_id)
    if campaign.is_active or campaign.status == Campaign.Status.PAUSED:
        messages.error(request, _("Cancel the campaign before deleting it."))
        return redirect("app:campaign_detail", campaign_id=campaign.public_id)
    audit.log("campaign.deleted", request=request, obj=campaign, changes={"name": campaign.name})
    campaign.delete()
    services.campaigns_changed(campaign)
    messages.success(request, _("The campaign is deleted."))
    return redirect("app:campaigns")


# --- Opt-outs -------------------------------------------------------------------------------------
@company_required
@feature_required("campaigns")
@require_perm(SEE)
def optout_list(request):
    queryset = OptOut.objects.for_company(request.company).select_related("contact", "campaign", "by")
    if is_datatable_request(request):
        return datatable_response(
            request,
            queryset,
            columns=["contact__full_name", "channel_type", "reason", "created_at", None],
            search=lambda qs, term: qs.filter(
                Q(contact__full_name__icontains=term) | Q(address__icontains=term)
            ),
            row_template="campaigns/_optout_row.html",
            default_order=["-created_at"],
        )
    return render(request, "campaigns/optouts.html", {"count": queryset.count()})


@company_required
@feature_required("campaigns")
@require_perm("campaigns.send")
@require_POST
def optout_delete(request, optout_id):
    optout = get_for_company_or_404(
        OptOut.objects.select_related("contact"), request.company, public_id=optout_id
    )
    services.opt_in(optout.contact, optout.channel_type, by=request.user)
    audit.log(
        "optout.removed",
        request=request,
        obj=optout.contact,
        changes={"channel": optout.channel_type, "contact": optout.contact.full_name},
    )
    messages.success(request, _("%(name)s can get campaigns again.") % {"name": optout.contact.full_name})
    return redirect("app:campaign_optouts")


@company_required
@require_perm("contacts.edit")
@require_POST
def contact_optout(request, contact_id):
    """Opt a contact out (or in) by hand, from the contact page."""
    contact = get_for_company_or_404(Contact.objects.alive(), request.company, public_id=contact_id)
    channel_type = request.POST.get("channel")
    if channel_type not in ("sms", "whatsapp", "email"):
        raise Http404
    if request.POST.get("allow") == "1":
        services.opt_in(contact, channel_type, by=request.user)
    else:
        services.opt_out(contact, channel_type, reason=OptOut.Reason.MANUAL, by=request.user)
    return redirect("app:contact_detail", contact_id=contact.public_id)


# --- Public: unsubscribe --------------------------------------------------------------------------
@csrf_exempt  # mail apps send the one-click POST (RFC 8058) without a form token; it only opts out
@limit_failures("unsubscribe")
def unsubscribe(request, code):
    public_id = from_short_id(code)
    recipient = (
        CampaignRecipient.objects.select_related("campaign__company", "campaign__channel_account", "contact")
        .filter(public_id=public_id)
        .first()
        if public_id
        else None
    )
    if recipient is None:
        raise Http404
    done = False
    if request.method == "POST":
        services.unsubscribe(recipient)
        if request.POST.get("List-Unsubscribe") == "One-Click":
            return HttpResponse(status=200)
        done = True
    already = (
        recipient.contact is not None
        and OptOut.objects.filter(
            contact=recipient.contact, channel_type=recipient.campaign.channel_type
        ).exists()
    )
    return render(
        request,
        "campaigns/unsubscribe.html",
        {"recipient": recipient, "company": recipient.campaign.company, "done": done or already},
    )
