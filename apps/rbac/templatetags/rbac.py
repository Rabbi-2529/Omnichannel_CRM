from django import template

register = template.Library()


@register.filter
def can(user, code: str) -> bool:
    """{% if request.user|can:"contacts.export" %} ... {% endif %}"""
    return bool(user and user.is_authenticated and user.can(code))
