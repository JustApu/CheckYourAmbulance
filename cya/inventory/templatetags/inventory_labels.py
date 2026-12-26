"""Template filters for human-readable Inventory item labels."""

from django import template

from cya.inventory.item_labels import item_label

register = template.Library()


@register.filter
def inventory_label(value):
    """Display an item, variant, or record carrying an item/variant relation."""
    return item_label(value)


@register.simple_tag
def inventory_choice(item, variant=None, unit=None):
    """Render an exact item/variant choice while keeping its value server-bound."""
    return item_label(item, variant, unit=unit)
