"""compute_totals(): the single implementation of PLAN.md's shared totals rule."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from cart.services import Totals, amount_to_free_delivery, compute_totals

from .factories import lines, make_coupon

pytestmark = pytest.mark.django_db

D = Decimal


def totals(amounts, coupon=None, payment_method=None, config=None):
    return compute_totals(lines(*amounts), coupon, payment_method, config)


def test_delivery_is_charged_below_the_threshold(config):
    result = totals(["398.00", "379.00"], config=config)

    assert (result.subtotal, result.discount, result.shipping, result.cod_charge) == (
        D("777.00"),
        D("0.00"),
        D("60.00"),
        D("0.00"),
    )
    assert result.total == D("837.00")


@pytest.mark.parametrize("amounts", [["999.00"], ["600.00", "699.00"]])
def test_delivery_is_free_at_or_above_the_threshold(config, amounts):
    result = totals(amounts, config=config)

    assert result.shipping == D("0.00")
    assert result.total == result.subtotal


def test_discount_is_taken_off_before_the_free_delivery_check(config):
    coupon = make_coupon(value="10")  # 10% of 1050 = 105 -> 945, below 999

    result = totals(["1050.00"], coupon=coupon, config=config)

    assert result.discount == D("105.00")
    assert result.shipping == D("60.00")
    assert result.total == D("1005.00")


def test_fixed_coupon_is_capped_at_the_subtotal(config):
    coupon = make_coupon(discount_type="fixed", value="500")

    result = totals(["199.00"], coupon=coupon, config=config)

    assert result.discount == D("199.00")
    assert result.shipping == D("60.00")  # 0 after the discount is still below the threshold
    assert result.total == D("60.00")


def test_percent_coupon_is_capped_by_max_discount(config):
    coupon = make_coupon(value="20", max_discount="150")

    result = totals(["1500.00"], coupon=coupon, config=config)

    assert result.discount == D("150.00")
    assert result.shipping == D("0.00")
    assert result.total == D("1350.00")


@pytest.mark.parametrize(
    ("payment_method", "cod_charge"),
    [("cod", D("40.00")), ("razorpay", D("0.00")), (None, D("0.00")), ("", D("0.00"))],
)
def test_cod_charge_only_for_cash_on_delivery(config, payment_method, cod_charge):
    result = totals(["500.00"], payment_method=payment_method, config=config)

    assert result.cod_charge == cod_charge
    assert result.total == D("560.00") + cod_charge


@pytest.mark.parametrize(
    ("coupon_fields", "error"),
    [
        ({"is_active": False}, "Coupon SAVE10 is no longer active."),
        ({"usage_limit": 1, "used_count": 1}, "Coupon SAVE10 has reached its usage limit."),
        (
            {"min_order_amount": "499"},
            "Coupon SAVE10 needs an order of ₹499 or more. Add ₹100 more to use it.",
        ),
    ],
)
def test_a_coupon_that_no_longer_applies_gives_no_discount(config, coupon_fields, error):
    coupon = make_coupon(**coupon_fields)

    result = totals(["399.00"], coupon=coupon, config=config)

    assert result.discount == D("0.00")
    assert result.coupon_code == "SAVE10"
    assert result.coupon_error == error
    assert result.total == D("459.00")


def test_expired_coupon_gives_no_discount(config):
    coupon = make_coupon(valid_until=timezone.now() - timedelta(seconds=1))

    result = totals(["399.00"], coupon=coupon, config=config)

    assert (result.discount, result.coupon_error) == (D("0.00"), "Coupon SAVE10 has expired.")


def test_valid_coupon_has_no_error(config):
    result = totals(["399.00"], coupon=make_coupon(), config=config)

    assert result.coupon_error == ""
    assert result.discount == D("39.90")


def test_empty_cart_owes_nothing(config):
    result = totals([], payment_method="cod", config=config)

    assert result == Totals(
        subtotal=D("0.00"),
        discount=D("0.00"),
        shipping=D("0.00"),
        cod_charge=D("0.00"),
        total=D("0.00"),
        free_shipping_threshold=D("999.00"),
    )


def test_every_amount_is_rounded_to_paise(config):
    coupon = make_coupon(value="12.5")

    result = totals(["199.00"], coupon=coupon, payment_method="cod", config=config)

    for amount in (result.subtotal, result.discount, result.shipping, result.cod_charge):
        assert amount.as_tuple().exponent == -2
    assert result.discount == D("24.88")
    assert result.total == D("274.12")  # 199 - 24.88 + 60 + 40


def test_free_delivery_progress(config):
    halfway = totals(["499.50"], config=config)
    unlocked = totals(["1200.00"], config=config)
    empty = totals([], config=config)

    assert halfway.free_shipping_remaining == D("500.00")  # 499.50, rounded up to a rupee
    assert halfway.free_shipping_progress == 50
    assert not halfway.free_shipping_unlocked
    assert unlocked.free_shipping_remaining == D("0.00")
    assert unlocked.free_shipping_unlocked
    assert unlocked.free_shipping_progress == 100
    assert empty.free_shipping_remaining == D("0.00")
    assert not empty.free_shipping_unlocked


def test_no_threshold_means_free_delivery_without_a_progress_bar(config):
    config.free_shipping_threshold = D("0")

    result = totals(["199.00"], config=config)

    assert result.shipping == D("0.00")
    assert result.free_shipping_remaining == D("0.00")
    assert not result.free_shipping_unlocked


# ---------- The free-delivery hint follows the coupon ----------


def welcome10():
    return make_coupon("WELCOME10", min_order_amount="499", max_discount="150")


@pytest.mark.parametrize(
    ("subtotal", "shown"),
    [
        ("917.00", "193.00"),  # WELCOME10 applies: 10% keeps coming off, ₹1,110 - ₹111 = ₹999
        ("358.00", "752.00"),  # below WELCOME10's ₹499: it starts to apply on the way up
    ],
)
def test_hint_counts_how_the_coupon_changes_as_the_order_grows(config, subtotal, shown):
    coupon = welcome10()

    result = totals([subtotal], coupon=coupon, config=config)

    assert result.shipping == D("60.00")
    assert result.free_shipping_remaining == D(shown)
    after = D(subtotal) + D(shown)
    assert totals([str(after)], coupon=coupon, config=config).shipping == D("0.00")
    assert totals([str(after - 1)], coupon=coupon, config=config).shipping == D("60.00")


def test_the_old_hints_really_left_delivery_charged(config):
    coupon = welcome10()

    # "Add ₹173.70 more" at ₹917: adding a ₹189 jar gives ₹1,106 - ₹110.60 = ₹995.40.
    assert totals(["1106.00"], coupon=coupon, config=config).shipping == D("60.00")
    # "Add ₹641 more" at ₹358: at ₹1,107 the coupon applies and ₹996.30 is still charged.
    assert totals(["1107.00"], coupon=coupon, config=config).total == D("1056.30")


@pytest.mark.parametrize(
    ("coupon_fields", "subtotal", "needed"),
    [
        (None, "199.00", "800.00"),
        (None, "199.50", "799.50"),
        ({"discount_type": "fixed", "value": "100"}, "500.00", "599.00"),  # 1099 - 100
        ({"value": "20", "max_discount": "100"}, "500.00", "599.00"),  # capped: 1099 - 100
        ({"value": "10", "min_order_amount": "1500"}, "500.00", "499.00"),  # free before it starts
        ({"value": "10", "is_active": False}, "500.00", "499.00"),  # unusable: no effect
        # 12.5% of 1141.71 is 142.71375, rounded to 142.71: exactly 999 left, a paisa below
        # the 1141.72 that the percentage alone suggests.
        ({"value": "12.5"}, "100.00", "1041.71"),
    ],
)
def test_amount_to_free_delivery_is_the_least_that_works(config, coupon_fields, subtotal, needed):
    coupon = make_coupon(**coupon_fields) if coupon_fields else None
    start = D(subtotal)

    needed_now = amount_to_free_delivery(start, coupon, config)

    assert needed_now == D(needed)
    # compute_totals agrees: free with that much more, still charged with a paisa less.
    assert totals([str(start + needed_now)], coupon=coupon, config=config).shipping == D("0")
    before = str(start + needed_now - D("0.01"))
    assert totals([before], coupon=coupon, config=config).shipping == D("60.00")


def test_no_hint_when_delivery_can_never_be_free(config):
    coupon = make_coupon(value="100")  # everything off, so the amount payable stays at ₹0

    result = totals(["300.00"], coupon=coupon, config=config)

    assert result.shipping == D("60.00")
    assert amount_to_free_delivery(D("300.00"), coupon, config) is None
    assert result.free_shipping_remaining == D("0.00")


def test_nothing_to_add_once_delivery_is_free(config):
    assert amount_to_free_delivery(D("1200.00"), None, config) == D("0")
    assert totals(["1200.00"], config=config).free_shipping_remaining == D("0.00")


def test_shown_hint_is_the_first_whole_rupee_that_gives_free_delivery(config):
    """Brute force with compute_totals as the judge, over several coupons and subtotals."""
    coupons = [
        None,
        welcome10(),
        make_coupon("FLAT100", discount_type="fixed", value="100"),
        make_coupon("BIG20", value="20", max_discount="100"),
        make_coupon("LATE15", value="15", min_order_amount="1200"),
        make_coupon("MIN300", discount_type="fixed", value="50", min_order_amount="300"),
    ]
    for coupon in coupons:
        for subtotal in ("150.00", "358.00", "498.99", "917.00", "1000.00"):
            result = totals([subtotal], coupon=coupon, config=config)
            if result.shipping == 0:
                assert result.free_shipping_remaining == D("0.00")
                continue
            first = next(
                extra
                for extra in range(3000)
                if totals([str(D(subtotal) + extra)], coupon=coupon, config=config).shipping == 0
            )
            assert result.free_shipping_remaining == D(first), (coupon, subtotal)
