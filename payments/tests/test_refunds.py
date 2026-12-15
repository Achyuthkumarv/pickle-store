from decimal import Decimal

import pytest
import requests
from razorpay.errors import BadRequestError

from orders.models import OrderStatus, OrderStatusLog
from orders.services import mark_paid, transition
from orders.tests.factories import order_for
from payments.services import PaymentGatewayError, RefundError, refund_order

from .factories import post_webhook, refund_event

pytestmark = pytest.mark.django_db

PAYMENT = "pay_Test0000000001"


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def reply(amount, refund_id="rfnd_Test0000000001", status="processed"):
    """What client.payment.refund() returns: the refund entity."""
    return {
        "id": refund_id,
        "entity": "refund",
        "amount": amount,
        "currency": "INR",
        "payment_id": PAYMENT,
        "notes": {},
        "receipt": None,
        "acquirer_data": {"arn": None},
        "created_at": 1758791000,
        "batch_id": None,
        "status": status,
        "speed_processed": "normal",
        "speed_requested": "normal",
    }


@pytest.fixture
def paid_order(online_order):
    """online_order (₹458: 2 × ₹199 + ₹60 delivery) paid with PAYMENT; stock 10 -> 8."""
    return mark_paid(online_order, PAYMENT, "checkout")


def refund_call(razorpay_api, index=-1):
    args, kwargs = razorpay_api.payment.refund.call_args_list[index]
    return args, kwargs


def test_refund_order_full_and_partial(paid_order, small, razorpay_api, admin_user):
    razorpay_api.payment.refund.return_value = reply(10000)

    refund = refund_order(paid_order, Decimal("100"), by=admin_user, reason="One jar broke")

    assert refund["id"] == "rfnd_Test0000000001"
    args, kwargs = refund_call(razorpay_api)
    assert args == (
        PAYMENT,
        {"speed": "normal", "notes": {"order_number": paid_order.number}, "amount": 10000},
    )
    assert kwargs == {"headers": {"X-Refund-Idempotency": f"{PAYMENT}-0-10000"}}
    # A partial refund: still paid, still confirmed, the money noted.
    assert (paid_order.status, paid_order.payment_status) == ("confirmed", "paid")
    assert paid_order.refunded_amount == Decimal("100.00")
    assert paid_order.razorpay_refund_id == "rfnd_Test0000000001"
    assert paid_order.refundable_amount == Decimal("358.00")
    assert (
        "Refund rfnd_Test0000000001 of ₹100 requested by admin@example.com: One jar broke. "
        "Refunded so far: ₹100 of ₹458." in paid_order.admin_note
    )
    assert stock(small) == 8
    # The rest: the balance, in full.
    razorpay_api.payment.refund.return_value = reply(35800, "rfnd_Test0000000002")

    refund_order(paid_order, by=admin_user)

    args, kwargs = refund_call(razorpay_api)
    assert args[1]["amount"] == 35800  # what is left, spelled out after a partial refund
    assert kwargs == {"headers": {"X-Refund-Idempotency": f"{PAYMENT}-10000-35800"}}
    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")
    assert paid_order.refunded_amount == Decimal("458.00") and paid_order.refundable_amount == 0
    assert paid_order.razorpay_refund_id == "rfnd_Test0000000002"
    log = OrderStatusLog.objects.filter(order=paid_order).last()
    assert (log.from_status, log.to_status, log.changed_by, log.note) == (
        "confirmed",
        "cancelled",
        admin_user,
        "Refunded in full (rfnd_Test0000000002)",
    )
    assert stock(small) == 10  # put back
    assert not paid_order.stock_deducted


def test_a_first_full_refund_leaves_the_amount_out(paid_order, small, razorpay_api):
    razorpay_api.payment.refund.return_value = reply(45800)

    refund_order(paid_order)

    args, kwargs = refund_call(razorpay_api)
    assert args == (PAYMENT, {"speed": "normal", "notes": {"order_number": paid_order.number}})
    assert kwargs == {"headers": {"X-Refund-Idempotency": f"{PAYMENT}-0-full"}}
    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")
    assert "requested by the store." in paid_order.admin_note
    assert stock(small) == 10


def test_a_full_refund_of_a_processing_order_cancels_it(paid_order, small, razorpay_api):
    transition(paid_order, OrderStatus.PROCESSING)
    razorpay_api.payment.refund.return_value = reply(45800)

    refund_order(paid_order)

    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")
    assert stock(small) == 10


@pytest.mark.parametrize("status", [OrderStatus.SHIPPED, OrderStatus.DELIVERED])
def test_a_full_refund_after_shipping_keeps_status_and_stock(
    paid_order, small, razorpay_api, status
):
    transition(paid_order, OrderStatus.SHIPPED)
    if status == OrderStatus.DELIVERED:
        transition(paid_order, OrderStatus.DELIVERED)
    razorpay_api.payment.refund.return_value = reply(45800)

    refund_order(paid_order)

    assert (paid_order.status, paid_order.payment_status) == (status, "refunded")
    assert paid_order.refunded_amount == Decimal("458.00")
    assert stock(small) == 8 and paid_order.stock_deducted  # the jars are with the customer
    assert not OrderStatusLog.objects.filter(order=paid_order, to_status="cancelled").exists()


def test_refunds_never_go_past_the_balance(paid_order, small, razorpay_api):
    razorpay_api.payment.refund.return_value = reply(40000)
    refund_order(paid_order, Decimal("400"))

    with pytest.raises(RefundError, match=r"at most ₹58 on order .* \(₹400 of ₹458 refunded"):
        refund_order(paid_order, Decimal("58.01"))

    assert razorpay_api.payment.refund.call_count == 1
    razorpay_api.payment.refund.return_value = reply(5800, "rfnd_Test0000000002")
    refund_order(paid_order, Decimal("58"))  # exactly the balance: a full refund
    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")
    with pytest.raises(RefundError, match="has been refunded in full already"):
        refund_order(paid_order, Decimal("1"))
    assert stock(small) == 10


@pytest.mark.parametrize("amount", [Decimal("0"), Decimal("-5"), Decimal("0.004")])
def test_a_refund_must_be_for_something(paid_order, razorpay_api, amount):
    with pytest.raises(RefundError, match="more than ₹0"):
        refund_order(paid_order, amount)

    razorpay_api.payment.refund.assert_not_called()


def test_refund_amounts_are_decimals(paid_order, razorpay_api):
    with pytest.raises(TypeError):
        refund_order(paid_order, 100.0)


@pytest.mark.parametrize("kind", ["pending", "cod", "free", "refunded"])
def test_only_a_paid_online_payment_can_be_refunded(config, small, razorpay_api, kind):
    message = "has been refunded in full already" if kind == "refunded" else "no online payment"
    if kind == "cod":
        order = order_for([(small, 1)])
    elif kind == "free":  # a ₹0 order: "paid", nothing taken online
        order = order_for([(small, 1)], payment_method="razorpay")
        order.payment_status, order.payment_method, order.total = "paid", "none", 0
        order.save()
    else:
        order = order_for([(small, 1)], payment_method="razorpay")
        if kind == "refunded":
            mark_paid(order, PAYMENT, "checkout")
            order.payment_status = "refunded"
            order.save()

    with pytest.raises(RefundError, match=message):
        refund_order(order)

    razorpay_api.payment.refund.assert_not_called()


def test_razorpay_refusing_the_refund_records_nothing(paid_order, small, razorpay_api):
    razorpay_api.payment.refund.side_effect = BadRequestError(
        "The refund amount provided is greater than amount captured"
    )

    with pytest.raises(PaymentGatewayError, match="greater than amount captured"):
        refund_order(paid_order)

    paid_order.refresh_from_db()
    assert (paid_order.status, paid_order.payment_status) == ("confirmed", "paid")
    assert paid_order.refunded_amount == 0 and paid_order.razorpay_refund_id == ""
    assert stock(small) == 8


def test_a_timeout_records_nothing_and_a_retry_is_the_same_request(paid_order, razorpay_api):
    razorpay_api.payment.refund.side_effect = requests.exceptions.ReadTimeout("slow")

    with pytest.raises(PaymentGatewayError, match="may or may not have been made"):
        refund_order(paid_order, Decimal("100"))

    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == 0
    razorpay_api.payment.refund.side_effect = None
    razorpay_api.payment.refund.return_value = reply(10000)
    refund_order(paid_order, Decimal("100"))
    first, retry = razorpay_api.payment.refund.call_args_list
    assert first == retry  # same body and X-Refund-Idempotency: Razorpay refunds once
    assert paid_order.refunded_amount == Decimal("100.00")


def test_the_same_refund_returned_again_is_counted_once(paid_order, razorpay_api):
    razorpay_api.payment.refund.return_value = reply(10000)
    refund_order(paid_order, Decimal("100"))

    record_again = reply(10000)  # e.g. an idempotent retry answering with the refund made before
    razorpay_api.payment.refund.return_value = record_again
    refund_order(paid_order, Decimal("100"))

    assert paid_order.refunded_amount == Decimal("100.00")


def test_no_refund_without_razorpay_keys(paid_order, razorpay_api, settings):
    settings.RAZORPAY_KEY_SECRET = ""

    with pytest.raises(PaymentGatewayError, match="not set up"):
        refund_order(paid_order)

    razorpay_api.payment.refund.assert_not_called()


# ---------- The refund.processed webhook ----------


def test_refund_webhook_confirms_the_stored_refund(client, paid_order, small, razorpay_api):
    razorpay_api.payment.refund.return_value = reply(10000)
    refund_order(paid_order, Decimal("100"))

    for event_id in ("evt_Test0000000001", "evt_Test0000000002"):  # delivered twice
        event = refund_event("rfnd_Test0000000001", PAYMENT, 10000, amount_refunded=10000)
        assert post_webhook(client, event, event_id=event_id).status_code == 200

    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == Decimal("100.00")
    assert paid_order.payment_status == "paid" and paid_order.status == "confirmed"
    assert paid_order.admin_note.count("Refund rfnd_Test0000000001 processed by Razorpay.") == 1
    assert stock(small) == 8


def test_dashboard_refund_via_webhook(client, paid_order, small):
    """Refunds made in the Razorpay dashboard follow the same rules as refund_order()."""
    partial = refund_event("rfnd_Dashboard00001", PAYMENT, 5000, amount_refunded=5000)

    post_webhook(client, partial, event_id="evt_Test0000000001")

    paid_order.refresh_from_db()
    assert (paid_order.status, paid_order.payment_status) == ("confirmed", "paid")
    assert paid_order.refunded_amount == Decimal("50.00")
    assert paid_order.razorpay_refund_id == "rfnd_Dashboard00001"
    assert (
        "Refund rfnd_Dashboard00001 of ₹50 reported by Razorpay. Refunded so far: ₹50 of ₹458."
        in paid_order.admin_note
    )
    rest = refund_event("rfnd_Dashboard00002", PAYMENT, 40800, amount_refunded=45800)

    post_webhook(client, rest, event_id="evt_Test0000000002")

    paid_order.refresh_from_db()
    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")
    assert paid_order.refunded_amount == Decimal("458.00")
    assert OrderStatusLog.objects.filter(order=paid_order).last().note == (
        "Refunded in full (rfnd_Dashboard00002)"
    )
    assert stock(small) == 10


def test_refund_webhooks_out_of_order_count_each_refund_once(client, paid_order):
    """Two dashboard refunds (₹30, then ₹20); Razorpay delivers the second one's event first."""
    second = refund_event("rfnd_Dashboard00002", PAYMENT, 2000, amount_refunded=5000)
    first = refund_event("rfnd_Dashboard00001", PAYMENT, 3000, amount_refunded=3000)

    post_webhook(client, second, event_id="evt_Test0000000002")
    post_webhook(client, first, event_id="evt_Test0000000001")

    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == Decimal("50.00")
    assert paid_order.payment_status == "paid"


def test_a_refund_whose_save_failed_is_picked_up_from_the_webhook(client, paid_order):
    """refund_order() made the refund at Razorpay but couldn't record it: the webhook does."""
    event = refund_event("rfnd_Test0000000001", PAYMENT, 45800, amount_refunded=45800)

    post_webhook(client, event)

    paid_order.refresh_from_db()
    assert (paid_order.status, paid_order.payment_status) == ("cancelled", "refunded")


def test_a_refund_webhook_without_the_payment_total_uses_the_refund_id(
    client, paid_order, razorpay_api
):
    razorpay_api.payment.refund.return_value = reply(10000)
    refund_order(paid_order, Decimal("100"))
    known = refund_event("rfnd_Test0000000001", PAYMENT, 10000)  # no payment entity
    new = refund_event("rfnd_Dashboard00001", PAYMENT, 2500)

    post_webhook(client, known, event_id="evt_Test0000000001")
    post_webhook(client, new, event_id="evt_Test0000000002")
    post_webhook(client, new, event_id="evt_Test0000000003")  # same refund, another event id

    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == Decimal("125.00")


def test_a_refund_of_an_unknown_payment_is_ignored(client, paid_order, caplog):
    event = refund_event("rfnd_Elsewhere00001", "pay_Elsewhere000001", 5000, amount_refunded=5000)

    assert post_webhook(client, event).status_code == 200

    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == 0
    assert "matches no store order" in caplog.text


def test_a_failed_refund_flags_the_order(client, paid_order, razorpay_api):
    razorpay_api.payment.refund.return_value = reply(45800)
    refund_order(paid_order)
    event = refund_event("rfnd_Test0000000001", PAYMENT, 45800, event_type="refund.failed")

    assert post_webhook(client, event).status_code == 200

    paid_order.refresh_from_db()
    assert paid_order.needs_attention
    assert "Refund rfnd_Test0000000001 of ₹458 failed at Razorpay." in paid_order.admin_note


def test_a_refund_event_without_a_refund_is_stored_as_ignored(client, paid_order):
    """Retrying wouldn't help, and Razorpay disables a webhook that fails for 24 hours."""
    from payments.models import WebhookEvent

    event = refund_event("rfnd_Test0000000001", PAYMENT, 45800)
    del event["payload"]["refund"]

    response = post_webhook(client, event)

    assert response.status_code == 200
    stored = WebhookEvent.objects.get()
    assert stored.processed and stored.error.startswith("Ignored: refund.processed without")
    paid_order.refresh_from_db()
    assert paid_order.refunded_amount == 0


def test_a_payment_for_a_cancelled_order_can_be_refunded(online_order, small, razorpay_api):
    from orders.services import expire_unpaid_order

    expire_unpaid_order(online_order)
    mark_paid(online_order, PAYMENT, "webhook")  # arrived after the cancellation: flagged
    razorpay_api.payment.refund.return_value = reply(45800)

    refund_order(online_order)

    assert (online_order.status, online_order.payment_status) == ("cancelled", "refunded")
    assert online_order.refunded_amount == Decimal("458.00")
    assert stock(small) == 10  # never taken, nothing put back
