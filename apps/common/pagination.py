from rest_framework.pagination import PageNumberPagination


class StablePageNumberPagination(PageNumberPagination):
    """
    PageNumberPagination that always pages over a *deterministic* order.

    Many models here are ordered by a column that is NOT unique (Payment by
    `-due_date`, Tenant by `-check_in`, transactions by `-date`...). When many
    rows share the same value, the database may return those tied rows in a
    different order for each page query, so a row can appear on page 1 AND
    page 2 (shown twice in the UI) while another is skipped entirely. Adding the
    primary key as a final tie-breaker makes every page query agree.
    """

    def paginate_queryset(self, queryset, request, view=None):
        if hasattr(queryset, "order_by") and hasattr(queryset, "query"):
            ordering = list(queryset.query.order_by) or list(queryset.model._meta.ordering)
            # Only touch plain "field" / "-field" orderings; leave expressions alone.
            if all(isinstance(o, str) for o in ordering) and not any(
                o.lstrip("-") in ("pk", "id") for o in ordering
            ):
                queryset = queryset.order_by(*ordering, "pk")
        return super().paginate_queryset(queryset, request, view)


class LargePageNumberPagination(StablePageNumberPagination):
    """
    Same stable paging, but with a much larger default page. The Receivables
    page needs the complete list of invoices, and the frontend fetches every
    page one after another - at 25 per page that is dozens of sequential
    requests (each one used to re-sync every open-ended tenant's rent schedule).
    """

    page_size = 500
    page_size_query_param = "page_size"
    max_page_size = 1000