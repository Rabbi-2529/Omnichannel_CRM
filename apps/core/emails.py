"""Emails are rendered from templates/emails/<name>_subject.txt, <name>.txt and <name>.html
and sent by Celery after the database transaction commits."""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import translation


def render_email(template: str, context: dict, language: str | None = None) -> tuple[str, str, str]:
    from .platform import brand

    names = brand()
    logo = names["brand_logo_url"]
    if logo.startswith("/"):  # mail apps need the full address
        logo = f"{settings.SITE_URL}{logo}"
    with translation.override(language or settings.LANGUAGE_CODE):
        ctx = {**names, "brand_logo_url": logo, "site_url": settings.SITE_URL, **context}
        subject = " ".join(render_to_string(f"emails/{template}_subject.txt", ctx).split())
        text = render_to_string(f"emails/{template}.txt", ctx)
        html = render_to_string(f"emails/{template}.html", ctx)
    return subject, text, html


def send_templated_email(to: str, template: str, context: dict, language: str | None = None) -> None:
    from .platform import from_email, mail_connection

    subject, text, html = render_email(template, context, language)
    message = EmailMultiAlternatives(subject, text, from_email(), [to], connection=mail_connection())
    message.attach_alternative(html, "text/html")
    message.send()


def queue_email(to: str, template: str, context: dict, language: str | None = None) -> None:
    """Send later through Celery. `context` must hold only JSON values (strings, numbers)."""
    from .tasks import send_email_task

    transaction.on_commit(
        lambda: send_email_task.delay(to=to, template=template, context=context, language=language)
    )
