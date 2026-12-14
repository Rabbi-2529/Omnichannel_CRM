"""How CRM records look in the API and in webhook payloads (the same shapes in both).

IDs are the records' public UUIDs. Times are ISO 8601 in UTC. Money is a string ("2500.00").
Writes go through the same services as the web pages (limits, timelines, automation, webhooks).
"""

from __future__ import annotations

from django.conf import settings
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.crm import services as crm
from apps.crm.models import Contact, CustomField
from apps.inbox.models import Conversation, Message
from apps.sales.models import Pipeline, Stage
from apps.tickets.models import Ticket


# --- Small references -----------------------------------------------------------------------------
class RefSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="public_id")


class UserRefSerializer(RefSerializer):
    name = serializers.CharField(source="full_name")
    email = serializers.EmailField()


class NamedRefSerializer(RefSerializer):
    name = serializers.CharField()


class ContactRefSerializer(RefSerializer):
    full_name = serializers.CharField()
    mobile = serializers.CharField()
    email = serializers.CharField()


class ChannelSerializer(RefSerializer):
    type = serializers.CharField()
    name = serializers.CharField()
    status = serializers.CharField()
    can_start = serializers.SerializerMethodField(
        help_text="True: a message can open a new conversation here"
    )

    @extend_schema_field(serializers.BooleanField())
    def get_can_start(self, channel) -> bool:
        from apps.channels.adapters import get_adapter

        return bool(get_adapter(channel).can_start)


class StageSerializer(RefSerializer):
    name = serializers.CharField()
    kind = serializers.CharField(help_text="open, won or lost")
    probability = serializers.IntegerField()


class PipelineSerializer(RefSerializer):
    name = serializers.CharField()
    is_default = serializers.BooleanField()
    stages = StageSerializer(many=True)


# --- Contacts -------------------------------------------------------------------------------------
class TagNamesField(serializers.ListField):
    """Tag names in and out (a list of text), for contacts."""

    child = serializers.CharField(max_length=60)

    def get_attribute(self, instance):
        return sorted(tag.name for tag in instance.tags.all())


class ContactSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    mobile = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
        help_text="Any format; saved as E.164 (+8801712345678)",
    )
    email = serializers.EmailField(required=False, allow_blank=True)
    lifecycle_stage = serializers.ChoiceField(choices=Contact.Stage.choices, required=False)
    language = serializers.ChoiceField(
        choices=["", *dict(settings.LANGUAGES)], required=False, allow_blank=True
    )
    tags = TagNamesField(required=False, help_text="Tag names; new names become new tags")
    custom_fields = serializers.DictField(required=False, help_text="Keys of the company's contact fields")
    source = serializers.CharField(read_only=True)
    account = NamedRefSerializer(read_only=True, allow_null=True)
    owner = UserRefSerializer(read_only=True, allow_null=True)

    class Meta:
        model = Contact
        fields = [
            "id",
            "full_name",
            "mobile",
            "email",
            "lifecycle_stage",
            "language",
            "tags",
            "custom_fields",
            "source",
            "account",
            "owner",
            "last_contacted_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["last_contacted_at", "created_at", "updated_at"]

    @property
    def company(self):
        return self.context["company"]

    def validate_mobile(self, value):
        if not value:
            return ""
        try:
            return crm.normalize_phone(value, crm.company_region(self.company))
        except ValueError as exc:
            raise serializers.ValidationError(_("This mobile number is not valid.")) from exc

    def validate_email(self, value):
        return crm.normalize_email(value) if value else ""

    def validate_custom_fields(self, value):
        known = set(
            CustomField.objects.for_company(self.company)
            .filter(entity=CustomField.Entity.CONTACT)
            .values_list("key", flat=True)
        )
        unknown = sorted(set(value) - known)
        if unknown:
            raise serializers.ValidationError(_("Unknown fields: %(keys)s") % {"keys": ", ".join(unknown)})
        for key, item in value.items():
            if item is not None and not isinstance(item, str | int | float | bool):
                raise serializers.ValidationError(
                    _("%(key)s must be text, a number or true/false.") % {"key": key}
                )
        return value

    def validate(self, attrs):
        current = self.instance
        name = attrs.get("full_name", current.full_name if current else "")
        mobile = attrs.get("mobile", current.mobile if current else "")
        email = attrs.get("email", current.email if current else "")
        if not (name or mobile or email):
            raise serializers.ValidationError(_("Give at least a name, a mobile number or an email."))
        if not name and current is None:
            attrs["full_name"] = mobile or email
        if "custom_fields" in attrs and current is not None:
            attrs["custom_fields"] = {**(current.custom_fields or {}), **attrs["custom_fields"]}
        return attrs


# --- Conversations and messages -------------------------------------------------------------------
class ConversationSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    channel = ChannelSerializer(source="channel_account")
    contact = ContactRefSerializer()
    assigned_to = UserRefSerializer(allow_null=True)
    team = NamedRefSerializer(allow_null=True)
    tags = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            "id",
            "status",
            "priority",
            "subject",
            "channel",
            "contact",
            "assigned_to",
            "team",
            "tags",
            "unread_count",
            "last_message_at",
            "last_message_preview",
            "waiting_since",
            "first_response_at",
            "resolved_at",
            "created_at",
        ]

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_tags(self, conversation) -> list[str]:
        return sorted(tag.name for tag in conversation.tags.all())


class AttachmentSerializer(serializers.Serializer):
    name = serializers.CharField(source="original_name")
    mime_type = serializers.CharField()
    size = serializers.IntegerField()


SENDER_NAMES = {"contact": "contact", "user": "agent", "bot": "bot", "system": "system", "api": "api"}


class MessageSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    conversation = serializers.UUIDField(source="conversation.public_id", read_only=True)
    sender = serializers.SerializerMethodField(help_text="contact, agent, bot, system or api")
    sender_name = serializers.SerializerMethodField()
    text = serializers.CharField(source="body")
    attachments = AttachmentSerializer(many=True)

    class Meta:
        model = Message
        fields = [
            "id",
            "conversation",
            "direction",
            "sender",
            "sender_name",
            "kind",
            "text",
            "status",
            "error",
            "attachments",
            "created_at",
            "sent_at",
            "delivered_at",
            "read_at",
        ]

    @extend_schema_field(serializers.CharField())
    def get_sender(self, message) -> str:
        return SENDER_NAMES.get(message.sender_type, message.sender_type)

    @extend_schema_field(serializers.CharField())
    def get_sender_name(self, message) -> str:
        if message.sender_user_id:
            return message.sender_user.full_name
        if message.sender_type == "api":
            return (message.payload or {}).get("api_key", "")
        if message.sender_type == "contact":
            return message.conversation.contact.full_name
        return ""


class TemplateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=512)
    language = serializers.CharField(max_length=20)
    variables = serializers.ListField(
        child=serializers.CharField(max_length=1000), required=False, default=list
    )


class SendMessageSerializer(serializers.Serializer):
    """Send to a phone / email (`channel` + `to`), to a contact (`channel` + `contact`), or as a
    reply in a conversation (`conversation`)."""

    conversation = serializers.UUIDField(required=False, help_text="Reply in this conversation")
    channel = serializers.UUIDField(required=False, help_text="The channel to send through (GET /channels/)")
    to = serializers.CharField(
        max_length=254, required=False, help_text="Mobile number (SMS, WhatsApp) or email address"
    )
    contact = serializers.UUIDField(required=False, help_text="Or a contact's id instead of `to`")
    name = serializers.CharField(
        max_length=150, required=False, help_text="Name for a new contact made from `to`"
    )
    text = serializers.CharField(
        max_length=10000, required=False, allow_blank=True, help_text="The message; for email, its body"
    )
    subject = serializers.CharField(max_length=255, required=False, allow_blank=True, help_text="Email only")
    template = TemplateSerializer(
        required=False, help_text="WhatsApp: an approved template, needed to write first"
    )

    def validate(self, attrs):
        if not attrs.get("conversation") and not attrs.get("channel"):
            raise serializers.ValidationError(_("Give a conversation, or a channel and a receiver."))
        if (
            attrs.get("channel")
            and not attrs.get("conversation")
            and not (attrs.get("to") or attrs.get("contact"))
        ):
            raise serializers.ValidationError(_("Say who gets it: `to` (number or email) or `contact`."))
        if not (attrs.get("text") or "").strip() and not attrs.get("template"):
            raise serializers.ValidationError(_("Write a text (or give a WhatsApp template)."))
        return attrs


# --- Deals ----------------------------------------------------------------------------------------
class DealSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="public_id")
    title = serializers.CharField()
    value = serializers.DecimalField(max_digits=14, decimal_places=2)
    currency = serializers.CharField()
    status = serializers.CharField(help_text="open, won or lost (follows the stage)")
    contact = ContactRefSerializer(allow_null=True)
    pipeline = NamedRefSerializer()
    stage = StageSerializer()
    owner = UserRefSerializer(allow_null=True)
    expected_close = serializers.DateField(allow_null=True)
    description = serializers.CharField()
    lost_reason = serializers.CharField()
    closed_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class DealWriteSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    value = serializers.DecimalField(max_digits=14, decimal_places=2, required=False, min_value=0)
    currency = serializers.CharField(max_length=3, min_length=3, required=False)
    contact = serializers.UUIDField(required=False, allow_null=True, help_text="A contact's id")
    pipeline = serializers.UUIDField(required=False, help_text="Default: the default pipeline")
    stage = serializers.UUIDField(
        required=False, help_text="Default: the pipeline's first open stage (GET /pipelines/)"
    )
    expected_close = serializers.DateField(required=False, allow_null=True)
    description = serializers.CharField(required=False, allow_blank=True)
    lost_reason = serializers.CharField(max_length=255, required=False, allow_blank=True)

    def validate_currency(self, value):
        return value.upper()

    def validate(self, attrs):
        company = self.context["company"]
        if "contact" in attrs:
            attrs["contact"] = _find(Contact.objects.alive(), company, attrs["contact"], "contact")
        pipeline = None
        if attrs.get("pipeline"):
            pipeline = _find(Pipeline.objects, company, attrs["pipeline"], "pipeline")
            attrs["pipeline"] = pipeline
        if attrs.get("stage"):
            stage = _find(Stage.objects.select_related("pipeline"), company, attrs["stage"], "stage")
            wanted = pipeline or (self.instance.pipeline if self.instance is not None else None)
            if wanted is not None and stage.pipeline_id != wanted.pk:
                raise serializers.ValidationError({"stage": _("This stage belongs to another pipeline.")})
            attrs["stage"] = stage
            if self.instance is None:
                attrs.setdefault("pipeline", stage.pipeline)
        return attrs


# --- Tickets --------------------------------------------------------------------------------------
class TicketSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="public_id")
    code = serializers.CharField(help_text="The number people see, e.g. T-1042")
    subject = serializers.CharField()
    description = serializers.CharField()
    status = serializers.CharField()
    priority = serializers.CharField()
    source = serializers.CharField()
    contact = ContactRefSerializer(allow_null=True)
    conversation = serializers.UUIDField(source="conversation.public_id", allow_null=True)
    assigned_to = UserRefSerializer(allow_null=True)
    first_response_due = serializers.DateTimeField(allow_null=True)
    resolve_due = serializers.DateTimeField(allow_null=True)
    first_response_at = serializers.DateTimeField(allow_null=True)
    first_response_breached = serializers.BooleanField()
    resolve_breached = serializers.BooleanField()
    resolved_at = serializers.DateTimeField(allow_null=True)
    closed_at = serializers.DateTimeField(allow_null=True)
    csat_rating = serializers.IntegerField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class TicketWriteSerializer(serializers.Serializer):
    subject = serializers.CharField(max_length=255)
    description = serializers.CharField(required=False, allow_blank=True)
    contact = serializers.UUIDField(required=False, allow_null=True, help_text="A contact's id")
    priority = serializers.ChoiceField(choices=Ticket.Priority.values, required=False)
    status = serializers.ChoiceField(choices=Ticket.Status.values, required=False)

    def validate(self, attrs):
        if "contact" in attrs:
            attrs["contact"] = _find(
                Contact.objects.alive(), self.context["company"], attrs["contact"], "contact"
            )
        return attrs


def _find(manager, company, public_id, field: str):
    """A row of this company by public id, or a field error (never another company's row)."""
    if public_id is None:
        return None
    found = manager.filter(company=company, public_id=public_id).first()
    if found is None:
        raise serializers.ValidationError({field: _("Not found.")})
    return found
