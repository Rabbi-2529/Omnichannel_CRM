from rest_framework.pagination import PageNumberPagination


class Pagination(PageNumberPagination):
    """?page=2&per_page=100. Answers {"count", "next", "previous", "results"}."""

    page_size = 50
    page_size_query_param = "per_page"
    max_page_size = 100
