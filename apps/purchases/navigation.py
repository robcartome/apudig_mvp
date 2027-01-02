from django.http import QueryDict
from django.urls import reverse


def document_list_url(request):
    """Restore the originating list without opening a preview or accepting an external URL."""
    params = request.POST if request.POST.get("next") == "list" else request.GET
    if params.get("next") != "list":
        return None
    query = QueryDict(params.get("return_query", ""), mutable=True)
    query.pop("preview", None)
    path = reverse("purchases:document_list")
    return f"{path}?{query.urlencode()}" if query else path
