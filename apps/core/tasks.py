import smtplib

from celery import shared_task

from .emails import send_templated_email


@shared_task(
    autoretry_for=(smtplib.SMTPException, OSError),
    retry_backoff=True,
    retry_backoff_max=600,
    max_retries=6,
    ignore_result=True,
)
def send_email_task(*, to: str, template: str, context: dict, language: str | None = None) -> None:
    send_templated_email(to, template, context, language)
