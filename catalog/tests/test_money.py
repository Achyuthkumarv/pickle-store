from decimal import Decimal

import pytest
from django.template import Context, Template

from catalog.templatetags.money import indian_grouping, rupee


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1250, "₹1,250"),
        (Decimal("1250.00"), "₹1,250"),
        (Decimal("1250.50"), "₹1,250.50"),
        (Decimal("1250.5"), "₹1,250.50"),
        (Decimal("199"), "₹199"),
        (Decimal("0.00"), "₹0"),
        (Decimal("1234567.89"), "₹12,34,567.89"),
        (Decimal("1234567.50"), "₹12,34,567.50"),
        (125000, "₹1,25,000"),
        (Decimal("99999"), "₹99,999"),
        (Decimal("100000.00"), "₹1,00,000"),
        (Decimal("12345678"), "₹1,23,45,678"),
        (Decimal("123456789.05"), "₹12,34,56,789.05"),
        (Decimal("-125000.5"), "-₹1,25,000.50"),
        ("99.9", "₹99.90"),
        (Decimal("0.005"), "₹0.01"),
        (Decimal("-50.00"), "-₹50"),
        (None, ""),
        ("", ""),
        ("not a number", ""),
    ],
)
def test_rupee_formatting(value, expected):
    assert rupee(value) == expected


@pytest.mark.parametrize(
    ("digits", "expected"),
    [("1", "1"), ("999", "999"), ("1000", "1,000"), ("10000", "10,000"), ("100000", "1,00,000")],
)
def test_indian_grouping(digits, expected):
    assert indian_grouping(digits) == expected


def test_rupee_filter_in_a_template():
    template = Template("{% load money %}{{ price|rupee }} / {{ total|rupee }}")

    assert template.render(Context({"price": Decimal("249.00"), "total": Decimal("1499.5")})) == (
        "₹249 / ₹1,499.50"
    )
