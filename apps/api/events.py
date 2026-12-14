"""The events the CRM raises for webhooks, called from the services where things happen.

Each function is cheap when no endpoint listens (see webhooks.emit). Payload data uses the same
shapes as the API (serializers), so a webhook and GET /api/v1/... show a record the same way.
"""

from __future__ import annotations

from .webhooks import emit


def _contact(contact) -> dict:
    from .serializers import ContactSerializer

    return ContactSerializer(contact).data


def _conversation(conversation) -> dict:
    from .serializers import ConversationSerializer

    conversation.refresh_from_db()
    return ConversationSerializer(conversation).data


def _message(message) -> dict:
    from .serializers import MessageSerializer

    message.refresh_from_db()
    return MessageSerializer(message).data


def _deal(deal) -> dict:
    from .serializers import DealSerializer

    deal.refresh_from_db()
    return DealSerializer(deal).data


def _ticket(ticket) -> dict:
    from .serializers import TicketSerializer

    ticket.refresh_from_db()
    return TicketSerializer(ticket).data


def contact_created(contact) -> None:
    emit(contact.company_id, "contact.created", lambda: {"contact": _contact(contact)})


def contact_updated(contact, changed) -> None:
    if changed:
        emit(
            contact.company_id,
            "contact.updated",
            lambda: {"contact": _contact(contact), "changed": sorted(changed)},
        )


def conversation_created(conversation) -> None:
    emit(
        conversation.company_id, "conversation.created", lambda: {"conversation": _conversation(conversation)}
    )


def conversation_changed(conversation, what: str) -> None:
    if what == "assigned":
        event = "conversation.assigned"
    elif what == "status":
        event = "conversation.status_changed"
    else:
        return
    emit(conversation.company_id, event, lambda: {"conversation": _conversation(conversation)})


def message_added(message) -> None:
    if message.is_note:
        return
    if message.direction == "in":
        if message.sender_type != "contact":
            return  # sent from the business's own phone / page elsewhere (an echo)
        event = "message.received"
    else:
        event = "message.sent"
    emit(message.company_id, event, lambda: {"message": _message(message)})


def message_status_changed(message) -> None:
    if message.direction == "out" and not message.is_note:
        emit(message.company_id, "message.status_changed", lambda: {"message": _message(message)})


def deal_created(deal) -> None:
    emit(deal.company_id, "deal.created", lambda: {"deal": _deal(deal)})


def deal_moved(deal, *, old_stage, won: bool, lost: bool) -> None:
    old = {"id": str(old_stage.public_id), "name": old_stage.name}
    emit(deal.company_id, "deal.stage_changed", lambda: {"deal": _deal(deal), "old_stage": old})
    if won:
        emit(deal.company_id, "deal.won", lambda: {"deal": _deal(deal)})
    if lost:
        emit(deal.company_id, "deal.lost", lambda: {"deal": _deal(deal)})


def ticket_created(ticket) -> None:
    emit(ticket.company_id, "ticket.created", lambda: {"ticket": _ticket(ticket)})


def ticket_status_changed(ticket, old: str) -> None:
    emit(ticket.company_id, "ticket.status_changed", lambda: {"ticket": _ticket(ticket), "old_status": old})
