"""Small display helpers for catalog templates: {% load catalog_tags %}.

https://docs.djangoproject.com/en/5.2/howto/custom-template-tags/#writing-custom-template-filters
"""

from django import template

register = template.Library()


@register.filter
def stock_state(variant, low_stock_threshold):
    """ "out", "low" or "in" for a variant, given SiteConfig.low_stock_threshold."""
    if variant is None or variant.stock <= 0:
        return "out"
    if variant.stock <= int(low_stock_threshold or 0):
        return "low"
    return "in"


@register.filter
def stock_label(variant, low_stock_threshold):
    """The stock line shown to customers: "In stock", "Only 3 left" or "Out of stock"."""
    state = stock_state(variant, low_stock_threshold)
    if state == "out":
        return "Out of stock"
    if state == "low":
        return f"Only {variant.stock} left"
    return "In stock"
