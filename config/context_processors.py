"""Small context processor: current querystring minus the ``page`` parameter,
so pagination links preserve filters without duplicating the page param."""


def pagination_context(request):
    params = request.GET.copy()
    params.pop("page", None)
    return {"qs_without_page": params.urlencode()}
