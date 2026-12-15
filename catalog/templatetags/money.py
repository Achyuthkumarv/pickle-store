"""{% load money %} then {{ amount|rupee }}: Indian rupees with Indian digit grouping.

"₹1,250" for whole rupees, "₹1,250.50" otherwise, and lakh/crore grouping for large amounts:
₹1,25,000 and ₹12,34,567.50. Grouping is done here rather than through the locale, because
Django ships no en_IN number formats.
Custom filters: https://docs.djangoproject.com/en/5.2/howto/custom-template-tags/#writing-custom-template-filters
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

register = template.Library()

PAISE = Decimal("0.01")


def indian_grouping(digits):
    """ "1234567" -> "12,34,567": the last three digits, then groups of two."""
    if len(digits) <= 3:
        return digits
    head, groups = digits[:-3], [digits[-3:]]
    while len(head) > 2:
        head, groups = head[:-2], [head[-2:], *groups]
    return ",".join([head, *groups])


@register.filter
def rupee(value):
    if value is None or value == "":
        return ""
    try:
        amount = Decimal(str(value)).quantize(PAISE, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return ""
    sign = "-" if amount < 0 else ""
    rupees, paise = divmod(abs(amount) * 100, 100)
    text = f"{sign}₹{indian_grouping(str(int(rupees)))}"
    return f"{text}.{int(paise):02d}" if paise else text
