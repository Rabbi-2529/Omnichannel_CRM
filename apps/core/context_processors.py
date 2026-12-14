from django.conf import settings
from django.urls import reverse

from . import platform
from . import theme as themes
from .menus import build_menu


def panel(request) -> dict:
    """Values every page needs: brand, theme, which layout, menu, company, real-time settings."""
    user = getattr(request, "user", None)
    context = {
        **platform.brand(),
        "debug": settings.DEBUG,
        "theme": themes.for_template(themes.defaults()),
    }
    if user is None or not user.is_authenticated:
        return context

    from apps.notifications.services import last_notification_id, unread_count

    company = getattr(request, "company", None)
    company_choices = themes.company_appearance(company)
    user_choices = themes.stored(user.appearance)
    can_set_company = company is not None and user.can("settings.company")
    context.update(
        {
            "layout": "layouts/root.html" if user.is_root_user else "layouts/app.html",
            "panel": "root" if user.is_root_user else "app",
            "menu": build_menu(request),
            "company": company,
            "theme": themes.for_template(themes.resolve(user_choices, company_choices)),
            "theme_choices": themes.choices(),
            "theme_config": {
                "user": user_choices,
                "company": company_choices,
                "defaults": themes.defaults(),
                "saveUrl": reverse("accounts:appearance"),
                "companyUrl": reverse("app:company_appearance") if can_set_company else "",
            },
            "realtime": {
                "path": "/ws/app/",
                "heartbeat": settings.REALTIME_HEARTBEAT_SECONDS,
                "loginUrl": reverse(settings.LOGIN_URL),
                "userId": user.pk,
                "lastNotificationId": last_notification_id(user),
                "sound": user.wants("sound"),
                "desktop": user.wants("desktop"),
            },
            "unread_notifications": unread_count(user),
            "impersonator": getattr(request, "impersonator", None),
        }
    )
    return context
