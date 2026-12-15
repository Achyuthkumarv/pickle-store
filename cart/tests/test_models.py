from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from cart.models import Cart, CartItem, Coupon

from .factories import make_cart, make_coupon

pytestmark = pytest.mark.django_db


def test_coupon_code_is_stored_in_capitals_without_spaces():
    coupon = make_coupon(code=" welcome10 ")

    coupon.refresh_from_db()
    assert coupon.code == "WELCOME10"
    assert str(coupon) == "WELCOME10"


def test_coupon_codes_are_unique_whatever_the_case():
    make_coupon(code="WELCOME10")
    duplicate = Coupon(code="welcome10", discount_type="percent", value=Decimal("5"))

    with pytest.raises(ValidationError) as error:
        duplicate.full_clean()

    assert "code" in error.value.message_dict


@pytest.mark.parametrize(
    ("fields", "field_with_error"),
    [
        ({"discount_type": "percent", "value": Decimal("120")}, "value"),
        (
            {"discount_type": "fixed", "value": Decimal("100"), "max_discount": Decimal("50")},
            "max_discount",
        ),
        ({"value": Decimal("0")}, "value"),
        ({"code": "SAVE 10"}, "code"),
    ],
)
def test_coupon_validation(fields, field_with_error):
    values = {"code": "SAVE10", "discount_type": "percent", "value": Decimal("10"), **fields}

    with pytest.raises(ValidationError) as error:
        Coupon(**values).full_clean()

    assert field_with_error in error.value.message_dict


def test_coupon_must_end_after_it_starts():
    now = timezone.now()
    coupon = Coupon(
        code="LATE", value=Decimal("10"), valid_from=now, valid_until=now - timedelta(days=1)
    )

    with pytest.raises(ValidationError) as error:
        coupon.full_clean()

    assert "valid_until" in error.value.message_dict


@pytest.mark.parametrize(
    ("discount_type", "value", "max_discount", "subtotal", "expected"),
    [
        ("percent", "10", None, "1127.00", "112.70"),
        ("percent", "10", "150", "2000.00", "150.00"),  # capped by max_discount
        ("percent", "12.5", None, "199.00", "24.88"),  # 24.875 rounds half up
        ("percent", "100", None, "450.00", "450.00"),
        ("fixed", "100", None, "450.00", "100.00"),
        ("fixed", "500", None, "450.00", "450.00"),  # never more than the subtotal
        ("fixed", "100", None, "0.00", "0.00"),
    ],
)
def test_discount_for(discount_type, value, max_discount, subtotal, expected):
    coupon = make_coupon(discount_type=discount_type, value=value, max_discount=max_discount)

    discount = coupon.discount_for(Decimal(subtotal))

    assert discount == Decimal(expected)
    assert discount.as_tuple().exponent == -2


def test_coupon_availability():
    now = timezone.now()
    assert make_coupon("OK").is_valid_now()
    assert make_coupon("OFF", is_active=False).availability_error() == (
        "Coupon OFF is no longer active."
    )
    assert make_coupon("OLD", valid_until=now - timedelta(minutes=1)).availability_error() == (
        "Coupon OLD has expired."
    )
    assert make_coupon("SOON", valid_from=now + timedelta(days=1)).availability_error() == (
        "Coupon SOON isn't valid yet."
    )
    assert make_coupon("USED", usage_limit=5, used_count=5).availability_error() == (
        "Coupon USED has reached its usage limit."
    )
    assert make_coupon("LEFT", usage_limit=5, used_count=4).is_valid_now()


def test_cart_count_subtotal_and_line_totals(small, large):
    cart = make_cart(lines=[(small, 2), (large, 1)])

    assert cart.item_count == 3
    assert cart.subtotal == Decimal("1097.00")
    assert [item.line_total for item in cart.items.all()] == [
        Decimal("398.00"),
        Decimal("699.00"),
    ]


def test_one_line_per_size(small):
    cart = make_cart(lines=[(small, 1)])

    with pytest.raises(IntegrityError), transaction.atomic():
        CartItem.objects.create(cart=cart, variant=small, quantity=2)


def test_lines_hold_at_least_one_jar(small):
    cart = Cart.objects.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        CartItem.objects.create(cart=cart, variant=small, quantity=0)


def test_touch_updates_the_timestamp(small):
    cart = make_cart(lines=[(small, 1)])
    Cart.objects.filter(pk=cart.pk).update(updated_at=timezone.now() - timedelta(days=40))

    cart.touch()

    cart.refresh_from_db()
    assert timezone.now() - cart.updated_at < timedelta(minutes=1)
