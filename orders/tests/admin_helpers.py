"""Helpers for the order admin tests (not collected: the file name doesn't start with test_)."""

from orders.services import mark_paid
from orders.tests.factories import order_for

CHANGELIST = "/manage/orders/order/"
PAYMENT = "pay_Test0000000001"


def change_url(order):
    return f"{CHANGELIST}{order.pk}/change/"


def step_url(order, step):
    return f"{CHANGELIST}{order.pk}/step/{step}/"


def cancel_url(order):
    return f"{CHANGELIST}{order.pk}/cancel/"


def refund_url(order):
    return f"{CHANGELIST}{order.pk}/refund/"


def run_action(client, action, *orders, follow=True, **data):
    """POST a bulk action from the order list, the way the list's form does."""
    payload = {"action": action, "_selected_action": [order.pk for order in orders], **data}
    return client.post(CHANGELIST, payload, follow=follow)


def messages_in(response):
    return [str(message) for message in response.context["messages"]]


def paid_online_order(variant, quantity=2, payment_id=PAYMENT):
    """An online order for `quantity` jars, paid (confirmed, stock taken)."""
    order = order_for([(variant, quantity)], payment_method="razorpay")
    return mark_paid(order, payment_id, "webhook")


def refund_reply(amount, refund_id="rfnd_Test0000000001", payment_id=PAYMENT):
    """What client.payment.refund() returns: the refund entity (amount in paise)."""
    return {
        "id": refund_id,
        "entity": "refund",
        "amount": amount,
        "currency": "INR",
        "payment_id": payment_id,
        "notes": {},
        "status": "processed",
        "speed_requested": "normal",
    }


def stock(variant):
    variant.refresh_from_db()
    return variant.stock
