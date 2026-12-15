"""{{ value|phone }}: one format for customers' phone numbers everywhere."""

import pytest
from django.template import Context, Template

from core.templatetags.phone import format_phone


@pytest.mark.parametrize(
    "value, shown",
    [
        ("9876543210", "+91 98765 43210"),
        ("+91 98765-43210", "+91 98765 43210"),
        ("919876543210", "+91 98765 43210"),
        ("098765 43210", "+91 98765 43210"),
        ("(98765) 43210", "+91 98765 43210"),
        ("12345", "12345"),  # not an Indian number: as typed
        ("+44 20 7946 0958", "+44 20 7946 0958"),
        ("call me", "call me"),
        ("", ""),
        (None, ""),
    ],
)
def test_format_phone(value, shown):
    assert format_phone(value) == shown


def test_the_filter():
    template = Template("{% load phone %}{{ number|phone }}")

    assert template.render(Context({"number": "9876543210"})) == "+91 98765 43210"
