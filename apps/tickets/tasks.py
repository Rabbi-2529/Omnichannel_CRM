from celery import shared_task


@shared_task(ignore_result=True)
def check_sla() -> dict:
    """SLA warnings and breach alerts (every minute)."""
    from . import services

    return services.check_sla()
