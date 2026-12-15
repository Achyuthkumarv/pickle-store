"""orders/workflow.py (the rules behind the admin's order buttons) and orders/badges.py."""

from decimal import Decimal

import pytest

from orders import workflow
from orders.badges import payment_label
from orders.models import Order
from orders.services import expire_unpaid_order, hold_payment, mark_cod_collected, transition

from .admin_helpers import paid_online_order, stock
from .factories import make_order, order_for

pytestmark = pytest.mark.django_db


def test_missing_shipping_details(config, small):
    order = order_for([(small, 1)])

    assert workflow.missing_shipping_details(order) == "the courier and the tracking number"
    order.tracking_courier = "DTDC"
    assert workflow.missing_shipping_details(order) == "the tracking number"
    order.tracking_courier, order.tracking_number = "  ", "D1"
    assert workflow.missing_shipping_details(order) == "the courier"
    order.tracking_courier = "DTDC"
    assert workflow.missing_shipping_details(order) == ""


def test_cancel_plans_say_what_happens(config, small):
    cod = order_for([(small, 2)])
    unpaid = order_for([(small, 1)], payment_method="razorpay")
    paid = paid_online_order(small, 1)
    shipped = transition(order_for([(small, 1)]), "shipped")
    cancelled = make_order(status="cancelled")

    assert workflow.cancel_plan(cod).summary == (
        "Cash on Delivery, nothing was paid. 2 jars go back into stock."
    )
    assert workflow.cancel_plan(unpaid).allowed
    assert "Razorpay is asked first" in workflow.cancel_plan(unpaid).summary
    assert not workflow.cancel_plan(paid).allowed
    assert workflow.cancel_plan(paid).summary.startswith("It was paid online: refund it instead")
    assert workflow.cancel_plan(shipped).summary == (
        "It has been shipped already, so it can't be cancelled."
    )
    assert workflow.cancel_plan(cancelled).summary == "It is already cancelled."
    hold_payment(unpaid, "pay_Test0000000007", "not captured yet")
    assert not workflow.cancel_plan(unpaid).allowed


def test_cancelling_a_cod_order_whose_cash_was_taken_says_to_return_it(config, small, admin_user):
    order = order_for([(small, 1)])
    mark_cod_collected(order, by=admin_user)

    plan = workflow.cancel_plan(order)
    done = workflow.cancel(order, admin_user)

    assert plan.summary == (
        "1 jar goes back into stock. You recorded ₹299 cash as collected: return it yourself."
    )
    assert done == f"Order {order.number} is cancelled and its jars are back in stock."
    assert stock(small) == 10


def test_cancelling_an_order_with_nothing_to_pay_restocks_it(config, small, admin_user):
    order = make_order(
        [(small, 1)], payment_method="none", payment_status="paid", total=Decimal("0.00")
    )

    assert workflow.cancel_plan(order).summary == (
        "No stock was taken for it, so stock doesn't change."
    )
    workflow.cancel(order, admin_user, "  test \n order ")

    order.refresh_from_db()
    assert order.status == "cancelled"
    assert order.status_logs.get().note == "Cancelled by admin@example.com: test order"


def test_expiring_an_unpaid_order_records_who_cancelled_it(config, small, admin_user):
    order = order_for([(small, 1)], payment_method="razorpay")

    assert expire_unpaid_order(order, note="Cancelled by staff", by=admin_user) is True

    log = Order.objects.get(pk=order.pk).status_logs.last()
    assert (log.to_status, log.changed_by, log.note) == (
        "cancelled",
        admin_user,
        "Cancelled by staff",
    )


def test_refund_outcomes(config, small):
    order = paid_online_order(small, 2)  # ₹458

    assert workflow.refund_outcome(order, Decimal("58")) == (
        "This is a partial refund: the payment stays “Paid” and the order keeps its status. "
        "₹400 can still be refunded later."
    )
    assert workflow.refund_outcome(order, Decimal("458")) == (
        "This refunds the order in full: it is cancelled and 2 jars go back into stock."
    )
    delivered = transition(transition(order, "shipped"), "delivered")
    assert workflow.refund_outcome(delivered, Decimal("458")).startswith(
        "This refunds the order in full: the payment becomes “Refunded”. The order stays "
        "delivered and stock doesn't change"
    )


def test_refund_blockers(config, small):
    cod = order_for([(small, 1)])
    unpaid = order_for([(small, 1)], payment_method="razorpay")
    paid = paid_online_order(small, 1)
    refunded = make_order(
        payment_method="razorpay",
        payment_status="refunded",
        razorpay_payment_id="pay_Test0000000003",
        total=Decimal("100.00"),
        refunded_amount=Decimal("100.00"),
    )

    assert workflow.refund_blocker(cod).startswith("It wasn't paid online")
    assert workflow.refund_blocker(unpaid).startswith("It wasn't paid online")
    assert workflow.refund_blocker(refunded) == "It has been refunded in full already."
    assert workflow.refund_blocker(paid) == ""


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"payment_method": "cod"}, ("COD: to collect", "new")),
        ({"payment_method": "cod", "payment_status": "cod_collected"}, ("COD: collected", "done")),
        (
            {"payment_method": "cod", "payment_status": "cod_collected", "status": "cancelled"},
            ("COD: collected", "alert"),
        ),
        ({"payment_method": "cod", "status": "cancelled"}, ("Not paid", "off")),
        (
            {"payment_method": "razorpay", "status": "pending_payment"},
            ("Not paid yet", "wait"),
        ),
        (
            {"payment_method": "razorpay", "status": "pending_payment", "payment_status": "failed"},
            ("Payment failed", "alert"),
        ),
        (
            {
                "payment_method": "razorpay",
                "status": "pending_payment",
                "razorpay_payment_id": "pay_Test0000000004",
            },
            ("Confirming payment", "wait"),
        ),
        ({"payment_method": "razorpay", "payment_status": "paid"}, ("Paid online", "done")),
        (
            {
                "payment_method": "razorpay",
                "payment_status": "paid",
                "refunded_amount": Decimal("100.00"),
            },
            ("Paid, ₹100 refunded", "done"),
        ),
        (
            {"payment_method": "razorpay", "payment_status": "paid", "status": "cancelled"},
            ("Paid, not refunded", "alert"),
        ),
        ({"payment_method": "razorpay", "payment_status": "refunded"}, ("Refunded", "off")),
        ({"payment_method": "none", "payment_status": "paid"}, ("Nothing to pay", "off")),
    ],
)
def test_payment_labels(fields, expected):
    assert payment_label(make_order(total=Decimal("500.00"), **fields)) == expected
