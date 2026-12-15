"""Star ratings: {% load ratings %} then {% for state in rating|star_states %}.

https://docs.djangoproject.com/en/5.2/howto/custom-template-tags/#writing-custom-template-filters
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def star_states(rating):
    """Five "full", "half" or "empty" states for a 0-5 rating, rounded to the nearest half star.

    4.8 -> 5 full stars; 4.3 -> 4 full and a half; 4.2 -> 4 full and an empty one.
    """
    try:
        halves = int((Decimal(str(rating)) * 2).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, TypeError):
        halves = 0
    halves = max(0, min(10, halves))
    return [
        "full" if halves >= 2 * star else "half" if halves == 2 * star - 1 else "empty"
        for star in range(1, 6)
    ]
