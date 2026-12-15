from decimal import Decimal

import pytest

from cart.models import Cart, CartItem, Coupon
from cart.services import billable_lines, cart_lines, compute_totals, remove_ordered_items
from cart.tests.factories import make_cart, make_coupon
from core.models import SiteConfig
from orders.models import Order, OrderStatus, OrderStatusLog, PaymentMethod, PaymentStatus
from orders.services import (
    CartEmpty,
    InvalidTransition,
    OutOfStock,
    TotalsChanged,
    create_order_from_cart,
    deduct_stock,
    mark_cod_collected,
    mark_paid,
    mark_payment_failed,
    quote_checkout,
    restock,
    transition,
)

from .factories import checkout_data, make_order, order_for, place_order

pytestmark = pytest.mark.django_db


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def cart_quantities(cart):
    return {item.variant.size_label: item.quantity for item in cart.items.select_related("variant")}


def place_order_with_key(cart, method, key):
    """create_order_from_cart() with the key of the totals the checkout page showed."""
    return create_order_from_cart(
        cart, checkout_data(payment_method=method), None, config=SiteConfig.get(), expected_key=key
    )


def statuses(order):
    return [(log.from_status, log.to_status, log.note) for log in order.status_logs.all()]


# ---------- Cash on Delivery ----------


def test_cod_order_is_a_confirmed_snapshot_of_the_cart(
    config, small, large, mailoutbox, django_capture_on_commit_callbacks
):
    coupon = make_coupon("SAVE10", value="10.00")
    cart = make_cart(lines=[(small, 2), (large, 1)], coupon=coupon)
    expected = compute_totals(billable_lines(cart_lines(cart)), coupon, "cod", config)

    with django_capture_on_commit_callbacks(execute=True):
        order = place_order(cart, "cod")

    order.refresh_from_db()
    assert order.number == f"PKL-{order.pk:05d}"
    assert (order.status, order.payment_method, order.payment_status) == (
        "confirmed",
        "cod",
        "cod_pending",
    )
    assert [
        (i.product_name, i.size_label, i.unit_price, i.quantity, i.line_total)
        for i in order.items.all()
    ] == [
        ("Mango Pickle", "250 g", Decimal("199.00"), 2, Decimal("398.00")),
        ("Mango Pickle", "1 kg", Decimal("699.00"), 1, Decimal("699.00")),
    ]
    assert (
        order.subtotal,
        order.discount_amount,
        order.shipping_charge,
        order.cod_charge,
        order.total,
    ) == (
        expected.subtotal,
        expected.discount,
        expected.shipping,
        expected.cod_charge,
        expected.total,
    )
    assert (order.subtotal, order.discount_amount, order.cod_charge, order.total) == (
        Decimal("1097.00"),
        Decimal("109.70"),
        Decimal("40.00"),
        Decimal("1087.30"),
    )
    assert order.coupon_code == "SAVE10"
    assert order.source_cart_id == cart.pk
    assert (order.full_name, order.phone, order.state) == ("Asha Rao", "9876543210", "TS")
    # Confirmed at once: stock, coupon count, cart, log and both emails.
    assert order.stock_deducted and not order.needs_attention
    assert (stock(small), stock(large)) == (8, 2)
    coupon.refresh_from_db()
    assert coupon.used_count == 1
    cart.refresh_from_db()
    assert cart.items.count() == 0 and cart.coupon is None
    assert statuses(order) == [("", "confirmed", "Order placed (Cash on Delivery)")]
    assert [message.to for message in mailoutbox] == [["asha@example.com"], ["owner@example.com"]]


def test_order_belongs_to_the_signed_in_customer(config, small, customer):
    order = order_for([(small, 1)], user=customer)

    assert order.user == customer


def test_a_guest_order_has_no_user(config, small, django_user_model):
    from django.contrib.auth.models import AnonymousUser

    assert order_for([(small, 1)], user=AnonymousUser()).user is None


def test_nothing_is_sent_or_saved_when_the_order_rolls_back(config, small, mailoutbox):
    """Emails are queued for after the commit: a failed transaction sends nothing."""
    cart = make_cart(lines=[(small, 2)])
    small.stock = 1
    small.save()

    with pytest.raises(OutOfStock):
        place_order(cart, "cod")

    assert Order.objects.count() == 0 and mailoutbox == []


# ---------- Online payment ----------


def test_online_order_waits_for_payment_and_leaves_the_cart_alone(
    config, small, mailoutbox, django_capture_on_commit_callbacks
):
    coupon = make_coupon("SAVE10", value="10.00")
    cart = make_cart(lines=[(small, 3)], coupon=coupon)

    with django_capture_on_commit_callbacks(execute=True):
        order = place_order(cart, "razorpay")

    order.refresh_from_db()
    assert (order.status, order.payment_status) == ("pending_payment", "pending")
    assert order.cod_charge == 0 and order.total == Decimal("597.30")  # 597 - 59.70 + 60
    assert order.coupon_code == "SAVE10"  # recorded now, counted when paid
    assert not order.stock_deducted and stock(small) == 10
    coupon.refresh_from_db()
    assert coupon.used_count == 0
    cart.refresh_from_db()
    assert cart_quantities(cart) == {"250 g": 3} and cart.coupon == coupon
    assert statuses(order) == [("", "pending_payment", "Order placed, awaiting payment")]
    assert mailoutbox == []


def test_mark_paid_confirms_the_order_exactly_once(
    config, small, medium, mailoutbox, django_capture_on_commit_callbacks
):
    coupon = make_coupon("SAVE10", value="10.00")
    cart = make_cart(lines=[(small, 2), (medium, 1)], coupon=coupon)
    order = place_order(cart, "razorpay")

    with django_capture_on_commit_callbacks(execute=True):
        mark_paid(order, "pay_ABC123", "checkout")
        mark_paid(order, "pay_ABC123", "webhook")

    assert (order.status, order.payment_status) == ("confirmed", "paid")
    assert order.razorpay_payment_id == "pay_ABC123" and order.paid_at is not None
    assert statuses(order) == [
        ("", "pending_payment", "Order placed, awaiting payment"),
        ("pending_payment", "confirmed", "Paid via checkout"),
    ]
    assert (stock(small), stock(medium)) == (8, 4)
    coupon.refresh_from_db()
    assert coupon.used_count == 1
    assert len(mailoutbox) == 2
    # The paid order's items left the cart it came from, and so did the coupon it used.
    cart.refresh_from_db()
    assert cart.items.count() == 0 and cart.coupon is None


def test_mark_paid_cleans_the_cart_without_a_session_keeping_later_additions(config, small, large):
    """A webhook has no browser session: the order finds its cart through source_cart_id."""
    cart = make_cart(lines=[(small, 2)])
    order = place_order(cart, "razorpay")
    # Meanwhile, in another tab, the customer adds another jar and a new size.
    CartItem.objects.filter(cart=cart, variant=small).update(quantity=3)
    CartItem.objects.create(cart=cart, variant=large, quantity=1)

    mark_paid(order, "pay_1", "webhook")

    assert cart_quantities(cart) == {"250 g": 1, "1 kg": 1}


def test_mark_paid_when_the_cart_is_gone(config, small):
    cart = make_cart(lines=[(small, 1)])
    order = place_order(cart, "razorpay")
    cart.delete()

    mark_paid(order, "pay_1", "webhook")

    assert order.status == "confirmed" and stock(small) == 9


def test_mark_paid_flags_a_shortage_but_still_confirms(config, small):
    order = order_for([(small, 3)], payment_method="razorpay")
    small.stock = 1  # others bought the rest while the customer was paying
    small.save()

    mark_paid(order, "pay_1", "webhook")

    assert order.status == "confirmed" and order.needs_attention
    assert "Short of stock: Mango Pickle (250 g) needed 3, only 1 left." in order.admin_note
    assert stock(small) == 0


def test_mark_paid_for_a_cancelled_order_records_the_money_and_flags_it(
    config, small, mailoutbox, django_capture_on_commit_callbacks
):
    order = order_for([(small, 1)], payment_method="razorpay")
    transition(order, OrderStatus.CANCELLED, note="Customer changed their mind")

    with django_capture_on_commit_callbacks(execute=True):
        mark_paid(order, "pay_late", "webhook")

    assert (order.status, order.payment_status) == ("cancelled", "paid")
    assert order.razorpay_payment_id == "pay_late" and order.needs_attention
    assert (
        "Refund the payment, or contact the customer and place a new order for them."
        in order.admin_note
    )
    assert "reinstate" not in order.admin_note
    assert not order.stock_deducted and stock(small) == 10 and mailoutbox == []


def test_a_different_second_payment_is_flagged_once(config, small):
    order = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(order, "pay_1", "checkout")

    mark_paid(order, "pay_2", "webhook")
    mark_paid(order, "pay_2", "webhook")

    assert order.razorpay_payment_id == "pay_1" and order.needs_attention
    assert order.admin_note.count("pay_2") == 1


def test_mark_payment_failed_keeps_the_order_open_for_another_try(config, small):
    order = order_for([(small, 1)], payment_method="razorpay")

    mark_payment_failed(order, "Payment declined by bank\n(test)")

    assert (order.status, order.payment_status) == ("pending_payment", "failed")
    assert order.can_retry_payment
    assert "Payment failed: Payment declined by bank (test)" in order.admin_note
    mark_paid(order, "pay_retry", "checkout")
    assert (order.status, order.payment_status) == ("confirmed", "paid")


def test_mark_payment_failed_never_touches_a_paid_order(config, small):
    order = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(order, "pay_1", "checkout")

    mark_payment_failed(order, "late failure event")

    assert (order.status, order.payment_status) == ("confirmed", "paid")
    assert "late failure" not in order.admin_note


# ---------- Nothing to pay ----------


def test_zero_total_order_needs_no_payment(
    config, small, mailoutbox, django_capture_on_commit_callbacks
):
    config.free_shipping_threshold = Decimal("0.00")
    config.save()
    coupon = make_coupon("FREEJAR", value="100.00")
    cart = make_cart(lines=[(small, 1)], coupon=coupon)
    assert quote_checkout(billable_lines(cart_lines(cart)), coupon, config).is_free

    with django_capture_on_commit_callbacks(execute=True):
        order = place_order(cart, payment_method=None, config=SiteConfig.get())

    order.refresh_from_db()
    assert (order.payment_method, order.payment_status, order.status) == (
        "none",
        "paid",
        "confirmed",
    )
    assert order.total == 0 and order.discount_amount == Decimal("199.00")
    assert order.paid_at is not None and order.stock_deducted and stock(small) == 9
    coupon.refresh_from_db()
    assert coupon.used_count == 1
    assert statuses(order) == [("", "confirmed", "Order placed. No payment due")]
    assert len(mailoutbox) == 2
    assert Cart.objects.get(pk=cart.pk).items.count() == 0


def test_a_zero_total_quote_offers_no_payment_method_but_a_cod_charge_quote_does(config, small):
    config.free_shipping_threshold = Decimal("0.00")
    coupon = make_coupon("FREEJAR", value="100.00")
    cart = make_cart(lines=[(small, 1)], coupon=coupon)
    lines = billable_lines(cart_lines(cart))

    assert quote_checkout(lines, coupon, config).methods == [PaymentMethod.NONE]
    config.free_shipping_threshold = Decimal("999.00")
    assert quote_checkout(lines, coupon, config).methods == ["razorpay", "cod"]


# ---------- Coupons ----------


def test_a_coupon_that_gives_nothing_is_neither_recorded_nor_counted(config, small):
    coupon = make_coupon("BIG500", value="10.00", min_order_amount="500.00")
    cart = make_cart(lines=[(small, 1)], coupon=coupon)

    order = place_order(cart, "cod")

    assert order.coupon_code == "" and order.discount_amount == 0
    coupon.refresh_from_db()
    assert coupon.used_count == 0
    cart.refresh_from_db()
    assert cart.coupon == coupon  # not the coupon the order used, so it stays on the cart


def test_coupon_used_up_by_someone_else_stops_the_order(config, small):
    """The coupon row is locked and read again inside the order's transaction."""
    coupon = make_coupon("LASTONE", value="10.00", usage_limit=1)
    cart = make_cart(lines=[(small, 2)], coupon=coupon)
    seen = quote_checkout(billable_lines(cart_lines(cart)), coupon, config)
    assert seen.totals["cod"].discount == Decimal("39.80")
    Coupon.objects.filter(pk=coupon.pk).update(used_count=1)  # another order took the last use

    with pytest.raises(TotalsChanged):
        place_order_with_key(cart, "cod", seen.keys["cod"])

    assert Order.objects.count() == 0 and stock(small) == 10
    coupon.refresh_from_db()
    assert coupon.used_count == 1
    fresh = quote_checkout(billable_lines(cart_lines(cart)), coupon, config)
    assert fresh.totals["cod"].coupon_error == "Coupon LASTONE has reached its usage limit."


def test_the_order_is_placed_for_the_totals_the_customer_saw(config, small):
    cart = make_cart(lines=[(small, 2)])
    seen = quote_checkout(billable_lines(cart_lines(cart)), None, config)

    order = place_order_with_key(cart, "cod", seen.keys["cod"])

    assert order.total == seen.totals["cod"].total


@pytest.mark.parametrize(
    "change",
    ["price", "quantity", "cod_charge", "delivery"],
)
def test_any_change_since_the_page_was_shown_stops_the_order(config, small, change):
    cart = make_cart(lines=[(small, 2)])
    seen = quote_checkout(billable_lines(cart_lines(cart)), None, config)
    if change == "price":
        small.price = Decimal("209.00")
        small.save()
    elif change == "quantity":
        CartItem.objects.filter(cart=cart).update(quantity=3)
    else:
        field = "cod_charge" if change == "cod_charge" else "flat_shipping_charge"
        setattr(config, field, Decimal("50.00"))
        config.save()

    with pytest.raises(TotalsChanged):
        place_order_with_key(cart, "cod", seen.keys["cod"])

    assert Order.objects.count() == 0


# ---------- Stock ----------


@pytest.mark.parametrize(
    "change, available, message",
    [
        ("short", 1, "Sorry, we only have 1 of Mango Pickle (250 g) left."),
        ("sold_out", 0, "Sorry, Mango Pickle (250 g) has just sold out."),
        ("unavailable", 0, "Sorry, Mango Pickle (250 g) is no longer available."),
    ],
)
def test_out_of_stock_at_checkout_places_nothing(config, small, change, available, message):
    cart = make_cart(lines=[(small, 2)])
    if change == "unavailable":
        small.is_active = False
    else:
        small.stock = available
    small.save()

    with pytest.raises(OutOfStock) as error:
        place_order(cart, "cod")

    assert error.value.variant == small and error.value.available == available
    assert str(error.value).startswith(message)
    assert Order.objects.count() == 0 and cart_quantities(cart) == {"250 g": 2}


def test_a_second_submit_finds_the_cart_empty(config, small):
    cart = make_cart(lines=[(small, 2)])
    place_order(cart, "cod")

    with pytest.raises(CartEmpty):
        place_order(cart, "cod")

    assert Order.objects.count() == 1 and stock(small) == 8


def test_deduct_stock_runs_once(config, small, medium):
    order = make_order([(small, 2), (medium, 1)])

    assert deduct_stock(order) is True
    assert deduct_stock(order) is False
    assert Order.objects.get(pk=order.pk).stock_deducted
    assert (stock(small), stock(medium)) == (8, 4)


def test_deduct_stock_shortage_sets_zero_and_flags_the_order(config, small):
    order = make_order([(small, 12)])

    deduct_stock(order)

    assert stock(small) == 0
    order.refresh_from_db()
    assert order.needs_attention and order.stock_deducted
    assert "Short of stock: Mango Pickle (250 g) needed 12, only 10 left." in order.admin_note


def test_deduct_stock_skips_deleted_sizes(config, small, medium):
    order = make_order([(small, 1), (medium, 1)])
    medium.delete()

    deduct_stock(order)

    assert stock(small) == 9 and Order.objects.get(pk=order.pk).stock_deducted


def test_restock_puts_the_jars_back_once(config, small, large):
    order = order_for([(small, 2), (large, 3)])
    assert (stock(small), stock(large)) == (8, 0)

    assert restock(order) is True
    assert restock(order) is False

    assert (stock(small), stock(large)) == (10, 3)
    assert not Order.objects.get(pk=order.pk).stock_deducted


# ---------- Status changes ----------


def test_the_whole_journey_is_logged(config, small, admin_user):
    order = make_order([(small, 1)], status=OrderStatus.PENDING_PAYMENT, payment_method="razorpay")

    for status in ("confirmed", "processing", "shipped", "delivered"):
        transition(order, status, by=admin_user, note=f"to {status}")

    order.refresh_from_db()
    assert order.status == "delivered"
    assert order.shipped_at is not None and order.delivered_at is not None
    logs = list(order.status_logs.all())
    assert [(log.from_status, log.to_status) for log in logs] == [
        ("pending_payment", "confirmed"),
        ("confirmed", "processing"),
        ("processing", "shipped"),
        ("shipped", "delivered"),
    ]
    assert {log.changed_by for log in logs} == {admin_user}


@pytest.mark.parametrize(
    "start, target",
    [
        ("delivered", "processing"),
        ("cancelled", "confirmed"),
        ("shipped", "cancelled"),
        ("pending_payment", "shipped"),
        ("confirmed", "confirmed"),
    ],
)
def test_transitions_outside_the_flow_are_refused(config, small, start, target):
    order = make_order([(small, 1)], status=start)

    with pytest.raises(InvalidTransition):
        transition(order, target)

    assert Order.objects.get(pk=order.pk).status == start
    assert not OrderStatusLog.objects.exists()


def test_a_stale_copy_can_not_skip_a_step(config, small):
    order = make_order([(small, 1)])
    stale = Order.objects.get(pk=order.pk)
    transition(order, OrderStatus.CANCELLED)

    with pytest.raises(InvalidTransition):
        transition(stale, OrderStatus.SHIPPED)  # the copy still says "confirmed"

    assert Order.objects.get(pk=order.pk).status == "cancelled"


def test_shipping_sends_the_shipped_email_after_the_commit(
    config, small, mailoutbox, django_capture_on_commit_callbacks
):
    order = make_order([(small, 1)], tracking_courier="DTDC", tracking_number="D1234567")

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        transition(order, OrderStatus.SHIPPED)

    assert len(callbacks) == 1
    assert len(mailoutbox) == 1
    assert "D1234567" in mailoutbox[0].body


def test_anonymous_changes_are_logged_without_a_person(config, small):
    from django.contrib.auth.models import AnonymousUser

    order = make_order([(small, 1)])

    transition(order, OrderStatus.PROCESSING, by=AnonymousUser())

    assert order.status_logs.get().changed_by is None


def test_mark_cod_collected(config, small, admin_user):
    order = order_for([(small, 1)])

    mark_cod_collected(order, by=admin_user)

    assert order.payment_status == PaymentStatus.COD_COLLECTED and order.paid_at is not None
    assert "Cash collected (marked by admin@example.com)." in order.admin_note
    with pytest.raises(InvalidTransition):
        mark_cod_collected(order)
    online = order_for([(small, 1)], payment_method="razorpay")
    with pytest.raises(InvalidTransition):
        mark_cod_collected(online)


# ---------- The cart after an order ----------


def test_remove_ordered_items_subtracts_and_clears_only_the_used_coupon(config, small, medium):
    coupon = make_coupon("SAVE10", value="10.00")
    other = make_coupon("OTHER", value="5.00")
    cart = make_cart(lines=[(small, 3), (medium, 1)], coupon=coupon)
    order = make_order([(small, 2), (medium, 1)], coupon_code="SAVE10")

    remove_ordered_items(cart.pk, order)

    cart.refresh_from_db()
    assert cart_quantities(cart) == {"250 g": 1} and cart.coupon is None
    cart.coupon = other
    cart.save()
    remove_ordered_items(cart.pk, make_order([(small, 1)], coupon_code="SAVE10"))
    cart.refresh_from_db()
    assert cart.items.count() == 0 and cart.coupon == other


def test_remove_ordered_items_without_a_cart_does_nothing(config, small):
    order = make_order([(small, 1)])

    remove_ordered_items(None, order)
    remove_ordered_items(987654, order)


# ---------- Fix round ----------


def test_a_coupon_pushed_past_its_limit_by_unpaid_orders_is_flagged_when_paid(config, small):
    coupon = make_coupon("ONCE", value="10.00", usage_limit=1)
    first = place_order(make_cart(lines=[(small, 1)], coupon=coupon), "razorpay")
    second = place_order(make_cart(lines=[(small, 1)], coupon=coupon), "razorpay")
    assert first.discount_amount > 0 and second.discount_amount > 0  # unpaid orders reserve nothing

    mark_paid(first, "pay_1", "webhook")
    mark_paid(second, "pay_2", "webhook")

    coupon.refresh_from_db()
    assert coupon.used_count == 2
    assert not first.needs_attention
    assert second.needs_attention
    assert "Coupon ONCE usage limit exceeded." in second.admin_note


def test_each_line_records_what_it_took(config, small, large):
    order = make_order([(small, 2), (large, 1)])

    deduct_stock(order)

    assert dict(order.items.values_list("size_label", "deducted_quantity")) == {
        "250 g": 2,
        "1 kg": 1,
    }


def test_restock_after_a_shortage_returns_only_what_was_taken(config, small):
    order = make_order([(small, 3)], status="pending_payment", payment_method="razorpay")
    small.stock = 1
    small.save()

    deduct_stock(order)
    assert stock(small) == 0 and order.items.get().deducted_quantity == 1

    restock(order)

    assert stock(small) == 1
    assert order.items.get().deducted_quantity == 0


def test_an_unknown_status_is_an_invalid_transition(config, small):
    order = make_order([(small, 1)])

    with pytest.raises(InvalidTransition, match="not an order status"):
        transition(order, "lost_in_transit")

    assert Order.objects.get(pk=order.pk).status == "confirmed"


def test_a_cod_charge_change_leaves_the_online_key_alone(config, small):
    cart = make_cart(lines=[(small, 1)])
    before = quote_checkout(billable_lines(cart_lines(cart)), None, config)
    config.cod_charge = Decimal("50.00")

    after = quote_checkout(billable_lines(cart_lines(cart)), None, config)

    assert after.keys["razorpay"] == before.keys["razorpay"]
    assert after.keys["cod"] != before.keys["cod"]


def test_logging_in_hands_unpaid_orders_to_the_customers_cart(
    client, config, small, medium, customer
):
    """merge_carts() deletes the guest cart: an unpaid order placed from it must still clean the
    cart its items now live in once it is paid."""
    from cart.tests.factories import add

    own = make_cart(user=customer, lines=[(medium, 1)])
    add(client, small, 2)
    guest_cart = Cart.objects.get(user__isnull=True)
    order = place_order(guest_cart, "razorpay")

    client.force_login(customer)  # user_logged_in merges the guest cart into the customer's

    order.refresh_from_db()
    assert order.source_cart_id == own.pk
    assert not Cart.objects.filter(pk=guest_cart.pk).exists()
    assert cart_quantities(own) == {"250 g": 2, "500 g": 1}
    mark_paid(order, "pay_1", "webhook")
    assert cart_quantities(own) == {"500 g": 1}


# ---------- One payment, one order ----------


def test_one_payment_id_confirms_one_order(config, small):
    from django.db import IntegrityError, transaction

    first = order_for([(small, 1)], payment_method="razorpay")
    second = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(first, "pay_Shared00000001", "checkout")

    mark_paid(second, "pay_Shared00000001", "webhook")

    assert (second.status, second.payment_status) == ("pending_payment", "pending")
    assert second.razorpay_payment_id == "" and second.needs_attention
    assert (
        f"Payment pay_Shared00000001 (webhook) is already recorded on order {first.number}, "
        "so it was not recorded here."
    ) in second.admin_note
    assert stock(small) == 9  # taken once, for the first order
    # The database says so too; empty ids ("no payment yet") never clash.
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.filter(pk=second.pk).update(razorpay_payment_id="pay_Shared00000001")
    assert Order.objects.filter(razorpay_payment_id="").count() == 1
