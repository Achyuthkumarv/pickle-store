"""A refund.processed that arrives before the payment was recorded here (webhooks are unordered,
and a payment can be refunded straight away): the refund is never lost, a full refund never
confirms the order, and a later payment.captured changes nothing."""

from decimal import Decimal

import pytest
from django.db.models import F

from orders.models import OrderStatusLog
from payments.models import WebhookEvent

from .factories import payment_entity, payment_event, post_webhook, refund_event

pytestmark = pytest.mark.django_db

PAY = "pay_Test0000000001"
TOTAL = 45800  # online_order: 2 × ₹199 + ₹60 delivery


def subjects(mailbox):
    return [message.subject for message in mailbox]


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def logs(order):
    return [(log.from_status, log.to_status, log.note) for log in order.status_logs.all()]


def capture(client, order, event_id="evt_Capture00000001"):
    return post_webhook(
        client, payment_event("payment.captured", payment_entity(order)), event_id=event_id
    )


def test_a_full_refund_before_the_capture_cancels_the_order_without_confirming_it(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks
):
    refund = refund_event(
        "rfnd_Early00000001",
        PAY,
        TOTAL,
        amount_refunded=TOTAL,
        order_id=online_order.razorpay_order_id,
    )

    with django_capture_on_commit_callbacks(execute=True):
        assert post_webhook(client, refund, event_id="evt_Refund0000001").status_code == 200
        assert capture(client, online_order).status_code == 200  # arrives later: no-op

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("cancelled", "refunded")
    assert online_order.razorpay_payment_id == PAY
    assert online_order.razorpay_refund_id == "rfnd_Early00000001"
    assert online_order.refunded_amount == Decimal("458.00")
    assert logs(online_order)[-1] == (
        "pending_payment",
        "cancelled",
        "Payment refunded before confirmation (rfnd_Early00000001)",
    )
    assert not OrderStatusLog.objects.filter(order=online_order, to_status="confirmed").exists()
    assert stock(small) == 10 and not online_order.stock_deducted
    # No confirmation (it never was confirmed), only the refund notice.
    assert subjects(mailoutbox) == [f"Refund for order {online_order.number} | Amma's Pickles"]
    assert all(event.processed and not event.error for event in WebhookEvent.objects.all())


def test_a_partial_refund_before_the_capture_confirms_then_counts_the_refund(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks
):
    refund = refund_event(
        "rfnd_Early00000001",
        PAY,
        10000,
        amount_refunded=10000,
        order_id=online_order.razorpay_order_id,
    )

    with django_capture_on_commit_callbacks(execute=True):
        post_webhook(client, refund, event_id="evt_Refund0000001")
        capture(client, online_order)

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.refunded_amount == Decimal("100.00")
    assert online_order.razorpay_payment_id == PAY
    confirmations = OrderStatusLog.objects.filter(order=online_order, to_status="confirmed")
    # One status change to confirmed; the refund is an event row (from and to both "confirmed").
    assert confirmations.exclude(from_status=F("to_status")).count() == 1
    assert confirmations.filter(from_status=F("to_status"), note__contains="rfnd_Early").exists()
    assert stock(small) == 8
    # Confirmed (customer and store), then the partial refund's own notice.
    assert subjects(mailoutbox)[-1] == f"Refund for order {online_order.number} | Amma's Pickles"
    assert len(mailoutbox) == 3


def test_the_capture_before_the_refund_still_counts_both_once(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks
):
    refund = refund_event(
        "rfnd_Late000000001",
        PAY,
        TOTAL,
        amount_refunded=TOTAL,
        order_id=online_order.razorpay_order_id,
    )

    with django_capture_on_commit_callbacks(execute=True):
        capture(client, online_order)
        post_webhook(client, refund, event_id="evt_Refund0000001")

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("cancelled", "refunded")
    assert online_order.refunded_amount == Decimal("458.00")
    assert stock(small) == 10  # taken when confirmed, put back when refunded in full
    # Confirmed first (customer and store), then cancelled by the full refund: one cancellation
    # notice that mentions the refund, no separate refund notice.
    assert len(mailoutbox) == 3
    assert mailoutbox[-1].subject == f"Order {online_order.number} cancelled | Amma's Pickles"
    assert "Your refund of ₹458 is on its way" in mailoutbox[-1].body


@pytest.mark.parametrize(("amount", "status"), [(TOTAL, "refunded"), (10000, "paid")])
def test_a_refund_without_the_order_id_waits_for_its_capture(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks, amount, status
):
    """Razorpay's refund events carry the payment entity with order_id; if one didn't, the refund
    is kept (ignored) and applied when payment.captured for the same payment arrives."""
    refund = refund_event("rfnd_Early00000001", PAY, amount, amount_refunded=amount)

    with django_capture_on_commit_callbacks(execute=True):
        post_webhook(client, refund, event_id="evt_Refund0000001")
        stored = WebhookEvent.objects.get(event_id="evt_Refund0000001")
        assert stored.processed and stored.error.startswith("Ignored: refund rfnd_Early00000001")
        capture(client, online_order)

    online_order.refresh_from_db()
    assert online_order.payment_status == status
    assert online_order.refunded_amount == Decimal(amount) / 100
    stored.refresh_from_db()
    assert stored.error == ""  # applied
    refund_notice = f"Refund for order {online_order.number} | Amma's Pickles"
    if status == "refunded":
        assert online_order.status == "cancelled" and stock(small) == 10
        assert subjects(mailoutbox) == [refund_notice]
    else:
        assert online_order.status == "confirmed" and stock(small) == 8
        assert len(mailoutbox) == 3 and subjects(mailoutbox)[-1] == refund_notice


def test_a_refund_that_matches_no_order_is_stored_and_answered_200(client, online_order):
    refund = refund_event(
        "rfnd_Stranger00001", "pay_Stranger000001", 5000, 5000, order_id="order_Stranger00001"
    )

    response = post_webhook(client, refund)

    assert response.status_code == 200
    stored = WebhookEvent.objects.get()
    assert stored.processed
    assert stored.error == (
        "Ignored: refund rfnd_Stranger00001 of payment pay_Stranger000001 matches no store order"
    )
    online_order.refresh_from_db()
    assert online_order.refunded_amount == 0 and online_order.payment_status == "pending"


def test_a_payment_for_no_store_order_is_stored_with_a_note(client, online_order):
    stranger = {**payment_entity(online_order), "order_id": "order_Stranger00001"}

    response = post_webhook(client, payment_event("payment.captured", stranger))

    assert response.status_code == 200
    stored = WebhookEvent.objects.get()
    assert stored.processed and stored.error.startswith("Ignored: payment pay_Test0000000001")
