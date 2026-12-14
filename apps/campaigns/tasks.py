"""Campaign jobs. All on the "campaigns" queue, so live chat never waits behind a campaign."""

from celery import shared_task


@shared_task(ignore_result=True)
def prepare_campaign(campaign_id: int) -> int:
    from . import services

    return services.prepare(campaign_id)


@shared_task(ignore_result=True)
def send_campaign_batch(campaign_id: int) -> str:
    from . import services

    return services.send_batch(campaign_id)


@shared_task(ignore_result=True)
def start_due_campaigns() -> int:
    from . import services

    return services.start_due()


@shared_task(ignore_result=True)
def poll_campaign_sms_reports() -> int:
    from . import services

    return services.poll_sms_reports()


@shared_task(ignore_result=True)
def fail_stuck_recipients() -> int:
    from . import services

    return services.fail_stuck()
