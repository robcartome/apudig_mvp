"""Shared row actions; each caller keeps its own URLs, forms and permission checks."""

from django import template
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

register = template.Library()


class TableActionsNode(template.Node):
    def __init__(self, quick, secondary):
        self.quick = quick
        self.secondary = secondary

    def render(self, context):
        # NodeList has already escaped variable values; preserve its rendered HTML.
        return render_to_string("components/table_actions.html", {
            "quick_actions": mark_safe(self.quick.render(context).strip()),
            "secondary_actions": mark_safe(self.secondary.render(context).strip()),
        })


@register.tag
def table_actions(parser, token):
    """Render quick actions and an optional, conditionally empty secondary slot."""
    quick = parser.parse(("secondary_actions", "endtable_actions"))
    separator = parser.next_token()
    secondary = template.NodeList()
    if separator.contents == "secondary_actions":
        secondary = parser.parse(("endtable_actions",))
        parser.delete_first_token()
    return TableActionsNode(quick, secondary)
