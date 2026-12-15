"""A payment that reached Razorpay but neither our verify endpoint nor the webhook (the customer
closed the tab during Checkout's countdown, the webhook is late or not set up)."""

from datetime import timedelta

import pytest
import requests
from django.core.management import call_command
from django.utils import timezone

from orders.models import Order, OrderStatus
from orders.services import mark_payment_failed
from payments.services import PaymentGatewayError, reconcile_order

from .factories import payment_entity

pytestmark = pytest.mark.django_db


def payments_of(*entities):
    return {"entity": "collection", "count": len(entities), "items": list(entities)}


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def test_reconcile_marks_a_captured_payment_paid(online_order, small, razorpay_api):
    failed = payment_entity(online_order, payment_id="pay_Failed0000000001", status="failed")
    razorpay_api.order.payments.return_value = payments_of(failed, payment_entity(online_order))

    assert reconcile_order(online_order) is True

    razorpay_api.order.payments.assert_called_once_with(online_order.razorpay_order_id)
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.razorpay_payment_id == "pay_Test0000000001" and stock(small) == 8
    assert online_order.status_logs.last().note == "Paid via payment check"
    assert reconcile_order(online_order) is False  # nothing waiting any more; no second call
    assert razorpay_api.order.payments.call_count == 1


@pytest.mark.parametrize("status", ["created", "failed", "refunded"])
def test_reconcile_leaves_an_unpaid_order_alone(online_order, small, razorpay_api, status):
    razorpay_api.order.payments.return_value = payments_of(
        payment_entity(online_order, status=status)
    )

    assert reconcile_order(online_order) is False

    online_order.refresh_from_db()
    assert online_order.payment_status == "pending" and stock(small) == 10


def test_reconcile_flags_a_payment_for_another_amount(online_order, razorpay_api):
    razorpay_api.order.payments.return_value = payments_of(
        payment_entity(online_order, amount=45000)
    )

    assert reconcile_order(online_order) is True

    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and online_order.needs_attention
    assert "amount mismatch" in online_order.admin_note


def test_reconcile_without_a_razorpay_order_asks_nothing(config, small, razorpay_api):
    from orders.tests.factories import order_for

    order = order_for([(small, 1)], payment_method="razorpay")

    assert reconcile_order(order) is False
    razorpay_api.order.payments.assert_not_called()


def test_reconcile_raises_a_gateway_error_when_razorpay_is_down(online_order, razorpay_api):
    razorpay_api.order.payments.side_effect = requests.exceptions.ConnectionError("down")

    with pytest.raises(PaymentGatewayError):
        reconcile_order(online_order)


# ---------- The pay page, visited again ----------


def test_a_return_visit_finds_the_payment_and_shows_the_order(
    client, online_order, razorpay_api, mailoutbox, django_capture_on_commit_callbacks
):
    razorpay_api.order.payments.return_value = payments_of(payment_entity(online_order))

    with django_capture_on_commit_callbacks(execute=True):
        response = client.get(online_order.get_pay_url())

    assert response.status_code == 302
    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    razorpay_api.order.payments.assert_called_once_with(
        online_order.razorpay_order_id, timeout=(3.05, 5)
    )
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and len(mailoutbox) == 2


def test_a_return_visit_still_opens_checkout_when_the_check_fails(
    client, online_order, razorpay_api
):
    razorpay_api.order.payments.side_effect = requests.exceptions.ReadTimeout("slow")

    response = client.get(online_order.get_pay_url())

    assert response.status_code == 200 and 'id="rzp-options"' in response.content.decode()
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_the_first_visit_does_not_ask_razorpay_about_payments(client, config, small, razorpay_api):
    from orders.tests.factories import order_for

    order = order_for([(small, 1)], payment_method="razorpay")

    assert client.get(order.get_pay_url()).status_code == 200

    razorpay_api.order.payments.assert_not_called()


def test_a_failed_attempt_is_not_mistaken_for_a_payment(client, online_order, razorpay_api):
    failed = payment_entity(online_order, payment_id="pay_Failed0000000001", status="failed")
    razorpay_api.order.payments.return_value = payments_of(failed)
    mark_payment_failed(online_order, "declined")

    response = client.get(online_order.get_pay_url())

    assert response.status_code == 200
    online_order.refresh_from_db()
    assert online_order.payment_status == "failed" and online_order.can_retry_payment


# ---------- expire_pending_orders ----------


def make_old(order):
    Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=72))


def test_expiry_never_cancels_an_order_razorpay_says_is_paid(
    online_order, small, razorpay_api, capsys
):
    make_old(online_order)
    razorpay_api.order.payments.return_value = payments_of(payment_entity(online_order))

    call_command("expire_pending_orders")

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert stock(small) == 8
    output = capsys.readouterr().out
    assert f"Paid at Razorpay, marked paid instead: {online_order.number}" in output
    assert "0 unpaid orders cancelled." in output


def test_expiry_skips_an_order_it_can_not_check(online_order, razorpay_api, capsys):
    make_old(online_order)
    razorpay_api.order.payments.side_effect = requests.exceptions.ConnectionError("down")

    call_command("expire_pending_orders")

    online_order.refresh_from_db()
    assert online_order.status == OrderStatus.PENDING_PAYMENT
    assert f"Skipped {online_order.number}" in capsys.readouterr().out


def test_expiry_cancels_an_order_that_was_never_paid(online_order, razorpay_api, capsys):
    make_old(online_order)
    failed = payment_entity(online_order, payment_id="pay_Failed0000000001", status="failed")
    razorpay_api.order.payments.return_value = payments_of(failed)

    call_command("expire_pending_orders")

    online_order.refresh_from_db()
    assert online_order.status == OrderStatus.CANCELLED
    assert "1 unpaid order cancelled." in capsys.readouterr().out


def test_a_dry_run_asks_razorpay_nothing(online_order, razorpay_api, capsys):
    make_old(online_order)

    call_command("expire_pending_orders", "--dry-run")

    razorpay_api.order.payments.assert_not_called()
    assert f"Would cancel {online_order.number}" in capsys.readouterr().out
