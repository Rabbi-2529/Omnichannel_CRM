from celery import shared_task


@shared_task(ignore_result=True)
def rollup_recent() -> int:
    """Every hour: today and yesterday of every company, so stored days are at most an hour old."""
    from . import services

    return services.rollup_recent(2)


@shared_task(ignore_result=True)
def rollup_nightly() -> int:
    """Every night: the last 35 days again (a conversation reopened, a deal moved back, a late rating)."""
    from . import services

    return services.rollup_recent(services.REFRESH_DAYS)
