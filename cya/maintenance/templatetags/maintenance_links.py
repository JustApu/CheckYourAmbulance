"""Links of the shared maintenance templates to pages of the module whose page is shown."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def maintenance_url(context, page, *args):
    """The page of this name in the module that ``_page`` put in the context."""
    from cya.maintenance.rule_pages import _url

    return _url(context["module"], page, *args)
