"""The public REST API, /api/v1/. Authentication, scopes and rate limits: auth.py. Errors: errors.py.

Every query is limited to the key's company; a record of another company is "not found".
Writes call the same services as the web pages, so limits, timelines, automation rules and
webhooks behave the same whether a person or a program made the change.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import mixins, serializers, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from apps.billing.limits import LimitReached
from apps.channels.adapters import get_adapter
from apps.channels.models import ChannelAccount, MessageTemplate
from apps.core import audit
from apps.crm import services as crm
from apps.crm.models import Contact
from apps.inbox import services as inbox
from apps.inbox.models import Conversation, Message
from apps.sales import services as sales
from apps.sales.models import Deal, Pipeline
from apps.tickets import services as tickets
from apps.tickets.models import Ticket

from . import serializers as s
from .catalog import SCOPES
from .errors import ApiError

ID = OpenApiParameter("id", OpenApiTypes.UUID, OpenApiParameter.PATH)
UPDATED_SINCE = OpenApiParameter(
    "updated_since", OpenApiTypes.DATETIME, description="Only records changed at or after this time"
)
ERRORS = {
    400: OpenApiResponse(description="Some fields are not valid (error.fields says which)"),
    401: OpenApiResponse(description="No key, or the key is not valid / revoked / expired"),
    403: OpenApiResponse(
        description="Missing scope, not in the plan, a plan limit, or the company is inactive"
    ),
    429: OpenApiResponse(description="Too many requests; wait Retry-After seconds"),
}


class ApiMixin:
    """Shared by every endpoint: the company of the key, and rate limit headers."""

    lookup_field = "public_id"
    lookup_url_kwarg = "id"
    lookup_value_converter = "uuid"

    @property
    def company(self):
        return self.request.auth.company

    @property
    def key(self):
        return self.request.auth

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        limit = getattr(request, "rate_limit", None)
        if limit:
            response["X-RateLimit-Limit"], response["X-RateLimit-Remaining"] = str(limit[0]), str(limit[1])
        return response

    def get_serializer_context(self):
        context = super().get_serializer_context()
        auth = getattr(self.request, "auth", None) if self.request is not None else None
        if hasattr(auth, "company"):
            context["company"] = auth.company
        return context

    @property
    def schema_only(self) -> bool:
        """True while the OpenAPI schema is made (there is no key then)."""
        return getattr(self, "swagger_fake_view", False)

    def updated_since(self, queryset):
        raw = self.request.query_params.get("updated_since")
        if raw:
            when = parse_datetime(raw.replace(" ", "+"))
            if when is None:
                raise ApiError(
                    400, "invalid", _("updated_since must be a date and time like 2026-12-01T00:00:00Z.")
                )
            queryset = queryset.filter(updated_at__gte=when)
        return queryset

    def audit(self, action_name: str, obj=None, **changes) -> None:
        audit.log(
            action_name,
            obj=obj,
            company=self.company,
            changes={**changes, "api_key": f"{self.key.name} ({self.key.prefix})"},
        )


def _uuid_param(value: str | None, name: str):
    if not value:
        return None
    try:
        return serializers.UUIDField().to_internal_value(value)
    except serializers.ValidationError as exc:
        raise ApiError(400, "invalid", _("%(name)s must be an id.") % {"name": name}) from exc


def _limit_error(exc: LimitReached) -> ApiError:
    return ApiError(403, "plan_limit", exc.messages[0])


# --- Who am I -------------------------------------------------------------------------------------
class KeyInfoSerializer(serializers.Serializer):
    company = serializers.CharField()
    key = serializers.CharField()
    scopes = serializers.ListField(child=serializers.CharField())
    rate_limit = serializers.CharField()


class MeView(ApiMixin, APIView):
    scope = ""

    @extend_schema(
        summary="Check the key",
        description="The company and the scopes of the key. Needs no scope: use it to test a key.",
        responses={200: KeyInfoSerializer, **ERRORS},
        tags=["Key"],
    )
    def get(self, request):
        from django.conf import settings

        return Response(
            {
                "company": self.company.name,
                "key": self.key.name,
                "scopes": [scope for scope in SCOPES if self.key.has_scope(scope)],
                "rate_limit": getattr(settings, "API_RATE_LIMIT", "120/min"),
            }
        )


# --- Contacts -------------------------------------------------------------------------------------
@extend_schema_view(
    list=extend_schema(
        summary="List contacts",
        parameters=[
            OpenApiParameter("search", str, description="Part of the name, mobile number or email"),
            OpenApiParameter("mobile", str, description="Exact mobile number (any format)"),
            OpenApiParameter("email", str, description="Exact email"),
            OpenApiParameter("tag", str, description="Tag name"),
            OpenApiParameter("lifecycle_stage", str, enum=list(Contact.Stage.values)),
            UPDATED_SINCE,
        ],
        responses={200: s.ContactSerializer(many=True), **ERRORS},
    ),
    retrieve=extend_schema(
        summary="Get a contact", parameters=[ID], responses={200: s.ContactSerializer, 404: None}
    ),
    create=extend_schema(
        summary="Add a contact",
        description="409 contact_exists when another contact has the same mobile number or email "
        "(error.existing is its id).",
        responses={201: s.ContactSerializer, 409: OpenApiResponse(description="Duplicate"), **ERRORS},
    ),
    partial_update=extend_schema(
        summary="Change a contact", parameters=[ID], responses={200: s.ContactSerializer}
    ),
    destroy=extend_schema(summary="Delete a contact", parameters=[ID], responses={204: None}),
)
class ContactViewSet(
    ApiMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    GenericViewSet,
):
    serializer_class = s.ContactSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    scopes = {
        "list": "contacts:read",
        "retrieve": "contacts:read",
        "create": "contacts:write",
        "partial_update": "contacts:write",
        "destroy": "contacts:write",
    }

    def get_queryset(self):
        if self.schema_only:
            return Contact.objects.none()
        queryset = (
            Contact.objects.alive()
            .filter(company=self.company)
            .select_related("account", "owner")
            .prefetch_related("tags")
            .order_by("-created_at", "-id")
        )
        if self.action != "list":
            return queryset
        params = self.request.query_params
        if params.get("search"):
            term = params["search"].strip()[:100]
            queryset = queryset.filter(
                Q(full_name__icontains=term) | Q(mobile__icontains=term) | Q(email__icontains=term)
            )
        if params.get("mobile"):
            try:
                mobile = crm.normalize_phone(params["mobile"], crm.company_region(self.company))
            except ValueError:
                return queryset.none()
            queryset = queryset.filter(mobile=mobile)
        if params.get("email"):
            queryset = queryset.filter(email=params["email"].strip().lower())
        if params.get("tag"):
            queryset = queryset.filter(tags__name__iexact=params["tag"].strip())
        if params.get("lifecycle_stage"):
            queryset = queryset.filter(lifecycle_stage=params["lifecycle_stage"])
        return self.updated_since(queryset)

    def _check_duplicate(self, data: dict, exclude=None) -> None:
        mobile, email = data.get("mobile"), data.get("email")
        if not mobile and not email:
            return
        query = Q()
        if mobile:
            query |= Q(mobile=mobile)
        if email:
            query |= Q(email=email)
        found = Contact.objects.alive().filter(query, company=self.company)
        if exclude is not None:
            found = found.exclude(pk=exclude.pk)
        found = found.first()
        if found is not None:
            raise ApiError(
                409,
                "contact_exists",
                _("Another contact already has this mobile number or email."),
                extra={"existing": str(found.public_id)},
            )

    def _split(self, data: dict):
        data = dict(data)
        tag_names = data.pop("tags", None)
        tags = crm.tags_by_name(self.company, tag_names, create=True) if tag_names is not None else None
        return data, tags

    def perform_create(self, serializer):
        self._check_duplicate(serializer.validated_data)
        data, tags = self._split(serializer.validated_data)
        try:
            contact = crm.create_contact(
                self.company, data=data, tags=tags or (), by=None, source=Contact.Source.API
            )
        except LimitReached as exc:
            raise _limit_error(exc) from exc
        serializer.instance = contact

    def perform_update(self, serializer):
        contact = serializer.instance
        self._check_duplicate(serializer.validated_data, exclude=contact)
        data, tags = self._split(serializer.validated_data)
        crm.update_contact(contact, data=data, tags=tags, by=None)
        contact.refresh_from_db()

    def perform_destroy(self, contact):
        crm.delete_contacts(self.company, Contact.objects.filter(pk=contact.pk), by=None)
        self.audit("api.contact_deleted", contact)


# --- Channels -------------------------------------------------------------------------------------
@extend_schema_view(
    list=extend_schema(
        summary="List channels",
        description="The channels messages can be sent through. can_start: a message can open a new "
        "conversation (SMS, email; WhatsApp with an approved template).",
        responses={200: s.ChannelSerializer(many=True), **ERRORS},
    )
)
class ChannelViewSet(ApiMixin, mixins.ListModelMixin, GenericViewSet):
    serializer_class = s.ChannelSerializer
    scope = ("conversations:read", "messages:send")
    pagination_class = None

    def get_queryset(self):
        if self.schema_only:
            return ChannelAccount.objects.none()
        return ChannelAccount.objects.filter(company=self.company).order_by("type", "name")


# --- Conversations --------------------------------------------------------------------------------
@extend_schema_view(
    list=extend_schema(
        summary="List conversations",
        parameters=[
            OpenApiParameter("status", str, enum=list(Conversation.Status.values)),
            OpenApiParameter("channel", OpenApiTypes.UUID),
            OpenApiParameter("contact", OpenApiTypes.UUID),
            UPDATED_SINCE,
        ],
        responses={200: s.ConversationSerializer(many=True), **ERRORS},
    ),
    retrieve=extend_schema(
        summary="Get a conversation", parameters=[ID], responses={200: s.ConversationSerializer}
    ),
)
class ConversationViewSet(ApiMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    serializer_class = s.ConversationSerializer
    scope = "conversations:read"

    def get_queryset(self):
        if self.schema_only:
            return Conversation.objects.none()
        queryset = (
            Conversation.objects.filter(company=self.company)
            .select_related("channel_account", "contact", "assigned_to", "team")
            .prefetch_related("tags")
            .order_by("-last_message_at", "-id")
        )
        if self.action != "list":
            return queryset
        params = self.request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("channel"):
            queryset = queryset.filter(channel_account__public_id=_uuid_param(params["channel"], "channel"))
        if params.get("contact"):
            queryset = queryset.filter(contact__public_id=_uuid_param(params["contact"], "contact"))
        return self.updated_since(queryset)

    @extend_schema(
        summary="Messages of a conversation",
        description="Newest first. Internal notes are not included.",
        parameters=[ID],
        responses={200: s.MessageSerializer(many=True)},
    )
    @action(detail=True, methods=["get"])
    def messages(self, request, id=None):
        conversation = self.get_object()
        queryset = (
            conversation.messages.exclude(kind=Message.Kind.NOTE)
            .select_related("sender_user", "conversation__contact")
            .prefetch_related("attachments")
            .order_by("-id")
        )
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(s.MessageSerializer(page, many=True).data)


# --- Messages -------------------------------------------------------------------------------------
class MessageViewSet(ApiMixin, GenericViewSet):
    serializer_class = s.MessageSerializer
    scopes = {"create": "messages:send", "retrieve": ("conversations:read", "messages:send")}

    def get_queryset(self):
        if self.schema_only:
            return Message.objects.none()
        return (
            Message.objects.filter(company=self.company)
            .exclude(kind=Message.Kind.NOTE)
            .select_related("conversation__contact", "sender_user")
            .prefetch_related("attachments")
        )

    @extend_schema(
        summary="Get a message",
        description="Follow a sent message: status goes queued → sent → delivered → read, or failed.",
        parameters=[ID],
        responses={200: s.MessageSerializer},
    )
    def retrieve(self, request, id=None):
        return Response(self.get_serializer(self.get_object()).data)

    @extend_schema(
        summary="Send a message",
        description=(
            "Three ways:\n\n"
            "* `channel` + `to`: a mobile number (SMS, WhatsApp) or email address. A new contact is "
            "made when nobody has it.\n"
            "* `channel` + `contact`: a contact's id.\n"
            "* `conversation`: a reply in that conversation.\n\n"
            "WhatsApp: outside the 24-hour window after the customer's last message only an approved "
            "`template` can be sent. Send an `Idempotency-Key` header (any text up to 40 characters) "
            "so a request sent twice sends one message; the repeat answers 200 with the first message."
        ),
        request=s.SendMessageSerializer,
        parameters=[OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER)],
        responses={
            201: OpenApiResponse(
                s.MessageSerializer,
                description="Queued; follow it with GET /messages/{id}/ or the message.status_changed event",
            ),
            200: OpenApiResponse(s.MessageSerializer, description="Repeat of an Idempotency-Key"),
            422: OpenApiResponse(description="cannot_send: the window is closed, the channel is off, ..."),
            **ERRORS,
        },
    )
    def create(self, request):
        data = s.SendMessageSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        data = data.validated_data
        idem = (request.headers.get("Idempotency-Key") or "").strip()[:40]
        client_id = f"api:{self.key.prefix}:{idem}" if idem else ""
        if client_id:
            existing = self.get_queryset().filter(client_id=client_id).first()
            if existing is not None:
                return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)

        template, body = self._template(data)
        try:
            with transaction.atomic():
                if data.get("conversation"):
                    conversation = Conversation.objects.filter(
                        company=self.company, public_id=data["conversation"]
                    ).first()
                    if conversation is None:
                        raise ApiError(
                            400,
                            "invalid",
                            _("Not found."),
                            extra={"fields": {"conversation": [_("Not found.")]}},
                        )
                    self._check_template_channel(template, conversation.channel_account)
                    if template is not None:
                        body = template.pop("_body")
                    message = inbox.send_message(
                        conversation,
                        user=None,
                        body=body,
                        template=template,
                        client_id=client_id,
                        api_key=self.key,
                    )
                else:
                    message = self._start(data, body, template, client_id)
        except inbox.LimitRefused as exc:
            raise ApiError(403, "plan_limit", str(exc)) from exc
        except inbox.SendRefused as exc:
            raise ApiError(422, "cannot_send", str(exc)) from exc
        except LimitReached as exc:
            raise _limit_error(exc) from exc
        message = self.get_queryset().get(pk=message.pk)
        return Response(self.get_serializer(message).data, status=status.HTTP_201_CREATED)

    def _template(self, data) -> tuple[dict | None, str]:
        text = (data.get("text") or "").strip()
        wanted = data.get("template")
        if not wanted:
            return None, text
        return {
            "name": wanted["name"],
            "language": wanted["language"],
            "variables": wanted["variables"],
        }, text

    def _check_template_channel(self, template, channel) -> MessageTemplate | None:
        """A template must be an approved one of this WhatsApp channel; fills in its text."""
        if template is None:
            return None
        if channel.type != "whatsapp":
            raise ApiError(400, "invalid", _("Templates are for WhatsApp channels only."))
        found = MessageTemplate.objects.filter(
            channel_account=channel,
            name=template["name"],
            language=template["language"],
            status=MessageTemplate.Status.APPROVED,
        ).first()
        if found is None:
            raise ApiError(
                400, "invalid", _("No approved template with this name and language on this channel.")
            )
        variables = [str(v).strip() for v in template["variables"]]
        if len(variables) != found.variable_count or not all(variables):
            raise ApiError(
                400,
                "invalid",
                _("This template needs %(count)s values.") % {"count": found.variable_count},
            )
        template["variables"] = variables
        template["_body"] = found.render(variables)
        return found

    def _start(self, data, body, template, client_id) -> Message:
        channel = ChannelAccount.objects.filter(company=self.company, public_id=data["channel"]).first()
        if channel is None:
            raise ApiError(400, "invalid", _("Not found."), extra={"fields": {"channel": [_("Not found.")]}})
        self._check_template_channel(template, channel)
        if template is not None:
            body = template.pop("_body")
        contact = self._receiver(channel, data)
        has_open = (
            Conversation.objects.filter(company=self.company, contact=contact, channel_account=channel)
            .exclude(status=Conversation.Status.RESOLVED)
            .exists()
        )
        if not has_open and not get_adapter(channel).can_start:
            raise ApiError(
                422,
                "cannot_send",
                _("%(channel)s cannot write first; reply when the customer writes.")
                % {"channel": channel.get_type_display()},
            )
        try:
            _conversation, message = inbox.start_conversation(
                channel,
                contact,
                user=None,
                body=body,
                subject=data.get("subject", ""),
                template=template,
                client_id=client_id,
                api_key=self.key,
            )
        except ValueError as exc:
            raise ApiError(422, "cannot_send", _("The contact has no address for this channel.")) from exc
        return message

    def _receiver(self, channel, data) -> Contact:
        if data.get("contact"):
            contact = Contact.objects.alive().filter(company=self.company, public_id=data["contact"]).first()
            if contact is None:
                raise ApiError(
                    400, "invalid", _("Not found."), extra={"fields": {"contact": [_("Not found.")]}}
                )
            return contact
        if channel.type not in ("sms", "whatsapp", "email"):
            raise ApiError(400, "invalid", _("Use `contact` or `conversation` for this channel."))
        try:
            address = inbox.normalize_address(channel.type, data["to"], self.company)
        except ValueError as exc:
            raise ApiError(
                400,
                "invalid",
                _("This is not a valid address."),
                extra={"fields": {"to": [_("This is not a valid address.")]}},
            ) from exc
        is_email = channel.type == "email"
        found = inbox.find_contact(
            self.company, phone="" if is_email else address, email=address if is_email else ""
        )
        if found is not None:
            return found
        details = {"full_name": (data.get("name") or "").strip()[:150] or address}
        details["email" if is_email else "mobile"] = address
        return crm.create_contact(self.company, data=details, by=None, source=Contact.Source.API)


# --- Deals ----------------------------------------------------------------------------------------
@extend_schema_view(
    list=extend_schema(
        summary="List pipelines and their stages", responses={200: s.PipelineSerializer(many=True)}
    )
)
class PipelineViewSet(ApiMixin, mixins.ListModelMixin, GenericViewSet):
    serializer_class = s.PipelineSerializer
    scope = "deals:read"
    pagination_class = None

    def get_queryset(self):
        if self.schema_only:
            return Pipeline.objects.none()
        sales.pipelines(self.company)  # makes the default pipeline when there is none yet
        return (
            Pipeline.objects.filter(company=self.company)
            .prefetch_related("stages")
            .order_by("sort_order", "id")
        )


@extend_schema_view(
    list=extend_schema(
        summary="List deals",
        parameters=[
            OpenApiParameter("status", str, enum=list(Deal.Status.values)),
            OpenApiParameter("pipeline", OpenApiTypes.UUID),
            OpenApiParameter("stage", OpenApiTypes.UUID),
            OpenApiParameter("contact", OpenApiTypes.UUID),
            UPDATED_SINCE,
        ],
        responses={200: s.DealSerializer(many=True), **ERRORS},
    ),
    retrieve=extend_schema(summary="Get a deal", parameters=[ID]),
    create=extend_schema(
        summary="Add a deal", request=s.DealWriteSerializer, responses={201: s.DealSerializer, **ERRORS}
    ),
    partial_update=extend_schema(
        summary="Change a deal",
        description="Send only the fields to change. Moving it to a won or lost stage closes it "
        "(lost_reason is kept for lost).",
        parameters=[ID],
        request=s.DealWriteSerializer,
        responses={200: s.DealSerializer, **ERRORS},
    ),
)
class DealViewSet(ApiMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    serializer_class = s.DealSerializer
    scopes = {
        "list": "deals:read",
        "retrieve": "deals:read",
        "create": "deals:write",
        "partial_update": "deals:write",
    }

    def get_queryset(self):
        if self.schema_only:
            return Deal.objects.none()
        queryset = (
            Deal.objects.filter(company=self.company)
            .select_related("contact", "pipeline", "stage", "owner")
            .order_by("-created_at", "-id")
        )
        if self.action != "list":
            return queryset
        params = self.request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        for name in ("pipeline", "stage", "contact"):
            if params.get(name):
                queryset = queryset.filter(**{f"{name}__public_id": _uuid_param(params[name], name)})
        return self.updated_since(queryset)

    def create(self, request):
        write = s.DealWriteSerializer(data=request.data, context=self.get_serializer_context())
        write.is_valid(raise_exception=True)
        data = dict(write.validated_data)
        data.pop("lost_reason", None)
        try:
            deal = sales.create_deal(self.company, data=data, by=None)
        except ValueError as exc:
            raise ApiError(400, "invalid", _("This stage belongs to another pipeline.")) from exc
        return Response(
            self.get_serializer(self.get_queryset().get(pk=deal.pk)).data, status=status.HTTP_201_CREATED
        )

    def partial_update(self, request, id=None):
        deal = self.get_object()
        write = s.DealWriteSerializer(
            deal, data=request.data, partial=True, context=self.get_serializer_context()
        )
        write.is_valid(raise_exception=True)
        data = dict(write.validated_data)
        pipeline = data.pop("pipeline", None)
        if pipeline is not None and pipeline.pk != deal.pipeline_id:
            sales.change_pipeline(deal, pipeline, by=None)
            deal.refresh_from_db()
            if "stage" not in data:
                data.pop("lost_reason", None)
        sales.update_deal(deal, data=data, by=None)
        return Response(self.get_serializer(self.get_queryset().get(pk=deal.pk)).data)


# --- Tickets --------------------------------------------------------------------------------------
@extend_schema_view(
    list=extend_schema(
        summary="List tickets",
        parameters=[
            OpenApiParameter("status", str, enum=list(Ticket.Status.values)),
            OpenApiParameter("priority", str, enum=list(Ticket.Priority.values)),
            OpenApiParameter("contact", OpenApiTypes.UUID),
            UPDATED_SINCE,
        ],
        responses={200: s.TicketSerializer(many=True), **ERRORS},
    ),
    retrieve=extend_schema(summary="Get a ticket", parameters=[ID]),
    create=extend_schema(
        summary="Create a ticket",
        request=s.TicketWriteSerializer,
        responses={201: s.TicketSerializer, **ERRORS},
    ),
    partial_update=extend_schema(
        summary="Change a ticket",
        description="Send only the fields to change.",
        parameters=[ID],
        request=s.TicketWriteSerializer,
        responses={200: s.TicketSerializer, **ERRORS},
    ),
)
class TicketViewSet(ApiMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    serializer_class = s.TicketSerializer
    scopes = {
        "list": "tickets:read",
        "retrieve": "tickets:read",
        "create": "tickets:write",
        "partial_update": "tickets:write",
    }

    def get_queryset(self):
        if self.schema_only:
            return Ticket.objects.none()
        queryset = (
            Ticket.objects.filter(company=self.company)
            .select_related("contact", "conversation", "assigned_to")
            .order_by("-created_at", "-id")
        )
        if self.action != "list":
            return queryset
        params = self.request.query_params
        for name in ("status", "priority"):
            if params.get(name):
                queryset = queryset.filter(**{name: params[name]})
        if params.get("contact"):
            queryset = queryset.filter(contact__public_id=_uuid_param(params["contact"], "contact"))
        return self.updated_since(queryset)

    def create(self, request):
        write = s.TicketWriteSerializer(data=request.data, context=self.get_serializer_context())
        write.is_valid(raise_exception=True)
        data = dict(write.validated_data)
        wanted_status = data.pop("status", None)
        ticket = tickets.create_ticket(self.company, data=data, by=None, source=Ticket.Source.API)
        if wanted_status and wanted_status != ticket.status:
            tickets.set_status(ticket, wanted_status, by=None)
        return Response(
            self.get_serializer(self.get_queryset().get(pk=ticket.pk)).data, status=status.HTTP_201_CREATED
        )

    def partial_update(self, request, id=None):
        ticket = self.get_object()
        write = s.TicketWriteSerializer(
            ticket, data=request.data, partial=True, context=self.get_serializer_context()
        )
        write.is_valid(raise_exception=True)
        data = write.validated_data
        if {"subject", "description", "contact"} & set(data):
            tickets.update_details(
                ticket,
                subject=data.get("subject", ticket.subject),
                description=data.get("description", ticket.description),
                contact=data.get("contact", ticket.contact),
                by=None,
            )
        if data.get("priority"):
            tickets.set_priority(ticket, data["priority"], by=None)
        ticket.refresh_from_db()
        if data.get("status"):
            tickets.set_status(ticket, data["status"], by=None)
        return Response(self.get_serializer(self.get_queryset().get(pk=ticket.pk)).data)
