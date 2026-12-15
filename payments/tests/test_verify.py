import logging

import pytest
import requests
from django.contrib.messages import get_messages
from django.test import Client

from orders.models import OrderStatus, OrderStatusLog
from orders.services import expire_unpaid_order

from .factories import VERIFY_URL, payment_entity, payment_event, post_webhook, verify_data

pytestmark = pytest.mark.django_db


UNVERIFIED_TEXT = (
    "We couldn't verify that payment. If money was deducted, it will be confirmed or refunded "
    "automatically — contact us before paying again."
)


def messages_of(response):
    return [(m.level_tag, str(m)) for m in get_messages(response.wsgi_request)]


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def confirmed_logs(order):
    return OrderStatusLog.objects.filter(order=order, to_status=OrderStatus.CONFIRMED).count()


def test_verify_view_marks_paid(
    client,
    online_order,
    small,
    razorpay_api,
    monkeypatch,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    monkeypatch.setattr("payments.services.verify_checkout_signature", lambda params: True)
    razorpay_api.payment.fetch.return_value = payment_entity(online_order)

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(VERIFY_URL, verify_data(online_order, signature="f" * 64))

    assert response.status_code == 302
    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.razorpay_payment_id == "pay_Test0000000001"
    assert stock(small) == 8  # 10 - 2, once
    assert confirmed_logs(online_order) == 1
    assert len(mailoutbox) == 2
    assert {tuple(m.to) for m in mailoutbox} == {("asha@example.com",), ("owner@example.com",)}
    razorpay_api.payment.fetch.assert_called_once_with("pay_Test0000000001")
    assert not online_order.needs_attention


def test_verify_with_razorpays_real_signature(client, online_order, small, razorpay_api):
    """The signature Checkout.js hands the handler (HMAC of "order_id|payment_id" with the key
    secret) checked by the SDK itself; nothing patched but the network."""
    razorpay_api.payment.fetch.return_value = payment_entity(online_order)

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid"
    placed = client.get(response["Location"]).content.decode()
    assert "Your order has been placed" in placed and "Paid online" in placed


def test_verify_view_rejects_bad_signature(client, online_order, small, razorpay_api, caplog):
    tampered = verify_data(online_order, payment_id="pay_Test0000000001")
    tampered["razorpay_payment_id"] = "pay_SomeoneElses0001"  # signed for another payment

    with caplog.at_level(logging.WARNING):
        response = client.post(VERIFY_URL, tampered)

    assert response.status_code == 302 and response["Location"] == online_order.get_pay_url()
    assert messages_of(response) == [("warning", UNVERIFIED_TEXT)]
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("pending_payment", "pending")
    assert online_order.razorpay_payment_id == "" and stock(small) == 10
    razorpay_api.payment.fetch.assert_not_called()
    assert "Checkout signature did not verify" in caplog.text


@pytest.mark.parametrize("signature", ["", "not-hex", "F" * 64, "é" * 64, "a" * 63, "0" * 64])
def test_malformed_or_wrong_signatures_never_pass(client, online_order, razorpay_api, signature):
    data = {**verify_data(online_order), "razorpay_signature": signature}

    response = client.post(VERIFY_URL, data)

    assert response.status_code == 302 and response["Location"] == online_order.get_pay_url()
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"
    razorpay_api.payment.fetch.assert_not_called()


def test_unknown_or_malformed_razorpay_order_ids_are_404(client, online_order, razorpay_api):
    data = verify_data(online_order)

    for order_id in ("", "order_DoesNotExist01", "order id with spaces", "x" * 41, "é"):
        assert client.post(VERIFY_URL, {**data, "razorpay_order_id": order_id}).status_code == 404
    assert client.get(VERIFY_URL).status_code == 405
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_verify_needs_the_csrf_token(online_order, razorpay_api):
    strict = Client(enforce_csrf_checks=True)

    assert strict.post(VERIFY_URL, verify_data(online_order)).status_code == 403
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


# ---------- The second check with Razorpay ----------


def test_amount_mismatch_is_paid_but_flagged(client, online_order, small, razorpay_api):
    razorpay_api.payment.fetch.return_value = payment_entity(online_order, amount=100)

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"].endswith("?placed=1")
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and online_order.status == "confirmed"
    assert online_order.needs_attention
    assert (
        "Payment pay_Test0000000001 was for ₹1, but the order total is ₹458: amount mismatch."
        in online_order.admin_note
    )


def test_a_failed_payment_is_not_marked_paid(client, online_order, small, razorpay_api):
    razorpay_api.payment.fetch.return_value = payment_entity(online_order, status="failed")

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == online_order.get_pay_url()
    assert messages_of(response) == [
        (
            "error",
            "Your payment didn't go through (Payment was unsuccessful due to a temporary "
            "issue.). Please try again.",
        )
    ]
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("pending_payment", "failed")
    assert online_order.can_retry_payment and stock(small) == 10
    assert "Payment failed: Payment was unsuccessful" in online_order.admin_note


def test_a_payment_of_another_razorpay_order_is_not_paid_and_the_order_stays_payable(
    client, online_order, small, razorpay_api
):
    razorpay_api.payment.fetch.return_value = {
        **payment_entity(online_order),
        "order_id": "order_SomeOtherOrder1",
    }

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == online_order.get_pay_url()
    assert messages_of(response) == [("warning", UNVERIFIED_TEXT)]
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending" and online_order.can_retry_payment
    assert online_order.razorpay_payment_id == ""  # never taken from the order it belongs to
    assert online_order.needs_attention
    assert "belongs to Razorpay order order_SomeOtherOrder1" in online_order.admin_note
    assert stock(small) == 10


def test_an_authorized_payment_is_marked_paid(client, online_order, razorpay_api):
    razorpay_api.payment.fetch.return_value = payment_entity(online_order, status="authorized")

    client.post(VERIFY_URL, verify_data(online_order))

    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and not online_order.needs_attention


@pytest.mark.parametrize(
    "error",
    [requests.exceptions.ConnectionError("no route"), requests.exceptions.ReadTimeout("slow")],
)
def test_razorpay_unreachable_pays_on_the_verified_signature(
    client, online_order, small, razorpay_api, caplog, error
):
    razorpay_api.payment.fetch.side_effect = error

    with caplog.at_level(logging.WARNING):
        response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"].endswith("?placed=1")
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8
    assert "to double-check it" in caplog.text


# ---------- With the webhook ----------


def test_verify_after_the_webhook_changes_nothing(
    client, online_order, small, razorpay_api, mailoutbox, django_capture_on_commit_callbacks
):
    payment = payment_entity(online_order)
    razorpay_api.payment.fetch.return_value = payment

    with django_capture_on_commit_callbacks(execute=True):
        assert post_webhook(client, payment_event("payment.captured", payment)).status_code == 200
        response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8
    assert confirmed_logs(online_order) == 1 and len(mailoutbox) == 2


def test_paying_an_order_that_was_cancelled_meanwhile(client, online_order, small, razorpay_api):
    expire_unpaid_order(online_order)
    razorpay_api.payment.fetch.return_value = payment_entity(online_order)

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == online_order.get_absolute_url()
    assert messages_of(response) == [
        (
            "warning",
            "We received your payment, but this order had already been cancelled. We'll contact "
            "you to send your order or refund the payment.",
        )
    ]
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("cancelled", "paid")
    assert online_order.needs_attention and stock(small) == 10


def test_an_expired_form_gets_the_friendly_403_page(online_order, razorpay_api):
    """django.views.csrf.csrf_failure renders templates/403_csrf.html (with the request)."""
    strict = Client(enforce_csrf_checks=True)

    response = strict.post(VERIFY_URL, verify_data(online_order))

    assert response.status_code == 403
    content = response.content.decode()
    assert "<h1>Your session expired</h1>" in content
    assert (
        "If you just completed a payment, don't pay again — it will be confirmed automatically. "
        "Check your email or track your order."
    ) in content
    assert 'href="/track/">Track your order</a>' in content
    assert 'href="/cart/">Go to your cart</a>' in content
    assert "Amma&#x27;s Pickles" in content  # the site's own header and footer
    assert '<meta name="robots" content="noindex">' in content
