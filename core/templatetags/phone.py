"""{{ value|phone }}: a customer's phone number the way the shop shows it, "+91 98765 43210".

Numbers are stored as the 10 digits of an Indian mobile (orders.forms.normalize_phone); an older
or hand-typed value ("+91 98765-43210", "098765 43210") is shown the same way, and anything that
isn't a 10-digit Indian number is shown as it was typed. One helper for every page, email and
admin list, so a number never looks different in two places. Python code uses format_phone().
"""

import re

from django import template

register = template.Library()

_PHONE_LIKE = re.compile(r"\+?[0-9\s().-]+")


def format_phone(value):
    text = " ".join(str(value or "").split())
    if not text or not _PHONE_LIKE.fullmatch(text):
        return text
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10:
        return text
    return f"+91 {digits[:5]} {digits[5:]}"


@register.filter
def phone(value):
    return format_phone(value)
