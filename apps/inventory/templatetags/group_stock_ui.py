from django import template
from django.core import signing

from ..group_stock_selectors import group_stock_stores
from ..views.operational_group_stock import DRAFT_SALT

register = template.Library()


@register.simple_tag(takes_context=True)
def can_consult_group_stock(context):
    request = context["request"]
    if not hasattr(request, "_can_consult_group_stock"):
        company = context.get("active_company")
        request._can_consult_group_stock = bool(
            request.active_store_id and company and company.group_id
            and group_stock_stores(request.user, company.group_id).filter(pk=request.active_store_id).exists()
        )
    return request._can_consult_group_stock


@register.simple_tag(takes_context=True)
def group_stock_sales_draft(context, document):
    if document and document.status == "DRAFT":
        request = context["request"]
        if str(document.store_id) == request.active_store_id:
            return signing.dumps([str(request.user.pk), request.active_store_id, str(document.pk)], salt=DRAFT_SALT)
    return ""
