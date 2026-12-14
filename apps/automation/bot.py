"""The simple menu bot (Settings -> Automation -> Menu bot).

A new conversation gets the greeting and the numbered menu. The customer's answer ("1", "2",
or the option's name) sends the conversation to that option's team; auto-assign then picks a
person of that team. A wrong answer gets the menu once more; after a second wrong answer the
conversation goes on without the bot. Email conversations never get the menu.

conversation.bot_state: "" (no bot), "menu" (asked once), "menu2" (asked twice).
"""

from __future__ import annotations

from django.db.models import Q

from .models import MenuBot


def bot_for(conversation) -> MenuBot | None:
    channel = conversation.channel_account
    if channel.type == "email":
        return None
    bot = MenuBot.objects.for_company(conversation.company_id).filter(is_active=True).first()
    if bot is None or not bot.options:
        return None
    chosen = list(bot.channels.values_list("pk", flat=True))
    if chosen and channel.pk not in chosen:
        return None
    if not conversation.company.has_feature("automation"):
        return None
    return bot


def menu_text(bot: MenuBot) -> str:
    lines = [bot.greeting.strip()] if bot.greeting.strip() else []
    for option in bot.options:
        lines.append(f"{option.get('key')} - {option.get('label')}")
    return "\n".join(lines)


def pick(bot: MenuBot, text: str) -> dict | None:
    answer = " ".join((text or "").split()).strip(" .)").casefold()
    if not answer:
        return None
    for option in bot.options:
        if (
            answer == str(option.get("key", "")).casefold()
            or answer == str(option.get("label", "")).casefold()
        ):
            return option
    return None


def _set_state(conversation, state: str) -> None:
    from apps.inbox.models import Conversation

    Conversation.objects.filter(pk=conversation.pk).update(bot_state=state)
    conversation.bot_state = state


def handle(conversation, message, *, is_new: bool) -> bool:
    """True when the bot is waiting for the customer's choice (so nobody is assigned yet)."""
    from apps.inbox.services import send_bot_message

    state = conversation.bot_state
    if not state and not (is_new and conversation.assigned_to_id is None):
        return False
    bot = bot_for(conversation)
    if bot is None:
        if state:
            _set_state(conversation, "")
        return False
    if not state:
        if send_bot_message(conversation, menu_text(bot), payload={"bot": "menu"}) is None:
            return False
        _set_state(conversation, "menu")
        return True
    option = pick(bot, message.body)
    if option is None:
        if state == "menu" and (bot.invalid_reply or "").strip():
            send_bot_message(
                conversation, f"{bot.invalid_reply.strip()}\n{menu_text(bot)}", payload={"bot": "menu"}
            )
            _set_state(conversation, "menu2")
            return True
        if state == "menu":
            send_bot_message(conversation, menu_text(bot), payload={"bot": "menu"})
            _set_state(conversation, "menu2")
            return True
        _set_state(conversation, "")
        return False
    _set_state(conversation, "")
    from apps.inbox import services as inbox
    from apps.inbox.models import ConversationEvent
    from apps.rbac.models import Team

    inbox.add_event(conversation, ConversationEvent.Kind.AUTOMATION, menu=str(option.get("label", "")))
    team = None
    if option.get("team"):
        team = Team.objects.filter(Q(company=conversation.company_id), public_id=option["team"]).first()
    if team is not None:
        inbox.set_team(conversation, team, by=None)
    if (bot.after_choice or "").strip():
        send_bot_message(
            conversation,
            bot.after_choice.replace("{option}", str(option.get("label", ""))),
            payload={"bot": "chosen"},
        )
    return False
