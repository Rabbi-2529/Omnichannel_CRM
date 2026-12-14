from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import services
from .models import Notification


@login_required
def dropdown(request):
    """The bell's list (loaded with HTMX when the bell is opened)."""
    items = Notification.objects.filter(user=request.user)[:10]
    return render(
        request,
        "notifications/_dropdown.html",
        {"items": items, "unread": services.unread_count(request.user)},
    )


@login_required
@require_POST
def open_notification(request, public_id):
    """Mark as read and go to its link. Only the owner's notifications can be found (others: 404)."""
    notification = get_object_or_404(Notification, public_id=public_id, user=request.user)
    services.mark_read(request.user, notification)
    link = notification.link
    if link and url_has_allowed_host_and_scheme(link, {request.get_host()}, request.is_secure()):
        return redirect(link)
    return redirect(request.META.get("HTTP_REFERER") or "home")


@login_required
@require_POST
def read_all(request):
    services.mark_all_read(request.user)
    if request.headers.get("HX-Request"):
        return HttpResponse(status=204)
    return redirect(request.META.get("HTTP_REFERER") or "home")
