from django.db.models import Model, QuerySet
from django.shortcuts import get_object_or_404


def get_for_company_or_404(model_or_queryset, company, **lookup):
    """get_object_or_404 limited to one company. A row of another company gives 404, never 403,
    so nobody can learn that the row exists."""
    if company is None:
        raise ValueError("get_for_company_or_404 needs a company")
    if isinstance(model_or_queryset, QuerySet):
        queryset = model_or_queryset
    elif isinstance(model_or_queryset, type) and issubclass(model_or_queryset, Model):
        queryset = model_or_queryset._default_manager.all()
    else:
        raise TypeError("model_or_queryset must be a model class or a queryset")
    return get_object_or_404(queryset.filter(company=company), **lookup)


def paginate(request, queryset, per_page: int = 25):
    """One page of `queryset` from ?page=N (out-of-range pages show the last page)."""
    from django.core.paginator import Paginator

    return Paginator(queryset, per_page).get_page(request.GET.get("page"))
