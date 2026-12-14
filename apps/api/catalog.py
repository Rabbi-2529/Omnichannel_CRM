"""What an API key may do (scopes) and what a webhook can listen to (events)."""

from django.utils.translation import gettext_lazy as _

# scope -> (group, label). A key gets only the scopes ticked when it is made.
SCOPES = {
    "contacts:read": (_("Contacts"), _("Read contacts")),
    "contacts:write": (_("Contacts"), _("Add, change and delete contacts")),
    "conversations:read": (_("Conversations"), _("Read conversations, messages and channels")),
    "messages:send": (_("Conversations"), _("Send messages")),
    "deals:read": (_("Deals"), _("Read deals and pipelines")),
    "deals:write": (_("Deals"), _("Add and change deals")),
    "tickets:read": (_("Tickets"), _("Read tickets")),
    "tickets:write": (_("Tickets"), _("Add and change tickets")),
}

# Scopes that also need a plan feature (the API answers 403 "not in your plan" without it).
SCOPE_FEATURES = {
    "deals:read": "sales",
    "deals:write": "sales",
    "tickets:read": "helpdesk",
    "tickets:write": "helpdesk",
}

# event -> (group, label)
EVENTS = {
    "contact.created": (_("Contacts"), _("A contact is added")),
    "contact.updated": (_("Contacts"), _("A contact is changed")),
    "conversation.created": (_("Conversations"), _("A conversation starts")),
    "conversation.assigned": (_("Conversations"), _("A conversation is assigned")),
    "conversation.status_changed": (_("Conversations"), _("A conversation is resolved, snoozed or reopened")),
    "message.received": (_("Messages"), _("A customer sends a message")),
    "message.sent": (_("Messages"), _("A message is sent to a customer")),
    "message.status_changed": (_("Messages"), _("A sent message is delivered, read or fails")),
    "deal.created": (_("Deals"), _("A deal is added")),
    "deal.stage_changed": (_("Deals"), _("A deal moves to another stage")),
    "deal.won": (_("Deals"), _("A deal is won")),
    "deal.lost": (_("Deals"), _("A deal is lost")),
    "ticket.created": (_("Tickets"), _("A ticket is created")),
    "ticket.status_changed": (_("Tickets"), _("A ticket's status changes")),
}
TEST_EVENT = "webhook.test"


def grouped(catalog: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(group, [(code, label), ...]), ...] in catalog order, for forms and the docs page."""
    groups: dict[str, list] = {}
    for code, (group, label) in catalog.items():
        groups.setdefault(str(group), []).append((code, str(label)))
    return list(groups.items())
