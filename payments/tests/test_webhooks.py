import hashlib
import json
import logging

import pytest
from django.test import Client

from orders.models import OrderStatus, OrderStatusLog
from orders.services import mark_paid
from payments.models import WebhookEvent

from .factories import (
    VERIFY_URL,
    WEBHOOK_URL,
    hmac_hex,
    payment_entity,
    payment_event,
    post_webhook,
    verify_data,
)

pytestmark = pytest.mark.django_db


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def confirmed_logs(order):
    return OrderStatusLog.objects.filter(order=order, to_status=OrderStatus.CONFIRMED).count()


def test_webhook_real_hmac(client, online_order, small, settings, mailoutbox):
    """payment.captured signed like Razorpay signs it: HMAC-SHA256 of the raw body with the
    webhook secret, checked by the SDK's own verify_webhook_signature (no network)."""
    settings.RAZORPAY_WEBHOOK_SECRET = "a-webhook-secret-set-in-the-dashboard"
    body = json.dumps(payment_event("payment.captured", payment_entity(online_order)))

    response = client.post(
        WEBHOOK_URL,
        data=body,
        content_type="application/json",
        HTTP_X_RAZORPAY_SIGNATURE=hmac_hex("a-webhook-secret-set-in-the-dashboard", body),
        HTTP_X_RAZORPAY_EVENT_ID="evt_Test0000000001",
    )

    assert response.status_code == 200
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.razorpay_payment_id == "pay_Test0000000001"
    assert stock(small) == 8
    event = WebhookEvent.objects.get()
    assert (event.event_id, event.event_type, event.processed, event.error) == (
        "evt_Test0000000001",
        "payment.captured",
        True,
        "",
    )
    assert event.payload == json.loads(body)
    assert [log.note for log in OrderStatusLog.objects.filter(to_status="confirmed")] == [
        "Paid via webhook"
    ]


@pytest.mark.parametrize(
    "signature",
    [None, "", "0" * 64, "F" * 64, "not a signature", "é" * 64],
)
def test_webhook_bad_signature_400(client, online_order, signature):
    body = json.dumps(payment_event("payment.captured", payment_entity(online_order)))
    headers = {"HTTP_X_RAZORPAY_EVENT_ID": "evt_Test0000000001"}
    if signature is not None:
        headers["HTTP_X_RAZORPAY_SIGNATURE"] = signature

    response = client.post(WEBHOOK_URL, data=body, content_type="application/json", **headers)

    assert response.status_code == 400
    assert WebhookEvent.objects.count() == 0
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_webhook_signed_with_another_secret_400(client, online_order):
    body = json.dumps(payment_event("payment.captured", payment_entity(online_order)))

    response = post_webhook(client, None, body=body, signature=hmac_hex("guessed", body))

    assert response.status_code == 400 and WebhookEvent.objects.count() == 0


def test_webhook_without_a_secret_refuses_everything(client, online_order, settings, caplog):
    """An empty secret would let anyone sign events (HMAC with an empty key)."""
    body = json.dumps(payment_event("payment.captured", payment_entity(online_order)))
    signature = hmac_hex("", body)
    settings.RAZORPAY_WEBHOOK_SECRET = ""

    with caplog.at_level(logging.ERROR):
        response = post_webhook(client, None, body=body, signature=signature)

    assert response.status_code == 400
    assert "RAZORPAY_WEBHOOK_SECRET is not set" in caplog.text
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_the_raw_body_is_what_is_verified(client, online_order):
    """Re-serialising the JSON (other spacing, other key order) changes the bytes, so a
    signature over one body never passes for the other."""
    data = payment_event("payment.captured", payment_entity(online_order))
    signed = json.dumps(data)
    reserialised = json.dumps(json.loads(signed), separators=(",", ":"), sort_keys=True)

    response = post_webhook(
        client, None, body=reserialised, signature=hmac_hex("test-webhook-secret-not-real", signed)
    )

    assert response.status_code == 400


def test_webhook_duplicate_event_id_processes_once(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks
):
    data = payment_event("payment.captured", payment_entity(online_order))

    with django_capture_on_commit_callbacks(execute=True):
        first = post_webhook(client, data, event_id="evt_Test0000000001")
        again = post_webhook(client, data, event_id="evt_Test0000000001")

    assert first.status_code == again.status_code == 200
    assert WebhookEvent.objects.count() == 1
    assert stock(small) == 8  # decremented once
    assert confirmed_logs(online_order) == 1 and len(mailoutbox) == 2


def test_order_paid_and_the_capture_event_both_arrive(
    client, online_order, small, mailoutbox, django_capture_on_commit_callbacks
):
    payment = payment_entity(online_order)

    with django_capture_on_commit_callbacks(execute=True):
        post_webhook(client, payment_event("order.paid", payment), event_id="evt_Test0000000001")
        post_webhook(
            client, payment_event("payment.captured", payment), event_id="evt_Test0000000002"
        )

    assert WebhookEvent.objects.filter(processed=True).count() == 2
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8
    assert confirmed_logs(online_order) == 1 and len(mailoutbox) == 2


def test_webhook_after_checkout_verify_is_idempotent(
    client, online_order, small, razorpay_api, mailoutbox, django_capture_on_commit_callbacks
):
    payment = payment_entity(online_order)
    razorpay_api.payment.fetch.return_value = payment

    with django_capture_on_commit_callbacks(execute=True):
        client.post(VERIFY_URL, verify_data(online_order))
        response = post_webhook(client, payment_event("payment.captured", payment))

    assert response.status_code == 200
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8
    assert confirmed_logs(online_order) == 1
    assert len(mailoutbox) == 2  # one confirmation, one owner alert
    assert not online_order.needs_attention


def test_webhook_amount_mismatch_flags_order(client, online_order, small):
    payment = payment_entity(online_order, amount=45700)

    post_webhook(client, payment_event("payment.captured", payment), event_id="evt_Test0000000001")
    post_webhook(client, payment_event("order.paid", payment), event_id="evt_Test0000000002")

    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and online_order.status == "confirmed"
    assert online_order.needs_attention
    line = "Payment pay_Test0000000001 was for ₹457, but the order total is ₹458: amount mismatch."
    assert online_order.admin_note.count(line) == 1  # noted once for both events
    assert stock(small) == 8


def test_payment_failed_marks_a_waiting_order(client, online_order):
    failed = payment_entity(online_order, payment_id="pay_Failed0000000001", status="failed")

    response = post_webhook(client, payment_event("payment.failed", failed))

    assert response.status_code == 200
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("pending_payment", "failed")
    assert online_order.can_retry_payment
    assert (
        "Payment failed: Payment was unsuccessful due to a temporary issue. "
        "(pay_Failed0000000001)" in online_order.admin_note
    )


def test_payment_failed_does_not_downgrade_paid_order(client, online_order, small):
    mark_paid(online_order, "pay_Test0000000001", "checkout")
    failed = payment_entity(online_order, payment_id="pay_Failed0000000001", status="failed")

    response = post_webhook(client, payment_event("payment.failed", failed))

    assert response.status_code == 200
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert "pay_Failed0000000001" not in online_order.admin_note
    assert WebhookEvent.objects.get().processed


def test_a_failure_then_a_success_arriving_out_of_order(client, online_order, small):
    captured = payment_entity(online_order, payment_id="pay_Second000000001")
    failed = payment_entity(online_order, payment_id="pay_First0000000001", status="failed")

    post_webhook(client, payment_event("payment.captured", captured), event_id="evt_Test0000000002")
    post_webhook(client, payment_event("payment.failed", failed), event_id="evt_Test0000000001")

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.razorpay_payment_id == "pay_Second000000001"


def test_unknown_events_are_stored_and_ignored(client, online_order):
    data = {**payment_event("payment.authorized", payment_entity(online_order))}

    response = post_webhook(client, data)

    assert response.status_code == 200
    event = WebhookEvent.objects.get()
    assert (event.event_type, event.processed) == ("payment.authorized", True)
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_a_payment_for_no_store_order_is_logged_and_ignored(client, online_order, caplog):
    payment = {**payment_entity(online_order), "order_id": "order_FromElsewhere01"}

    with caplog.at_level(logging.WARNING):
        response = post_webhook(client, payment_event("payment.captured", payment))

    assert response.status_code == 200
    assert WebhookEvent.objects.get().processed
    assert "matches no store order" in caplog.text
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending"


def test_without_an_event_id_the_body_hash_is_the_key(client, online_order, small):
    data = payment_event("payment.captured", payment_entity(online_order))
    body = json.dumps(data)

    post_webhook(client, data, event_id=None, body=body)
    post_webhook(client, data, event_id=None, body=body)
    post_webhook(client, data, event_id="x" * 65, body=body)  # too long to be an id

    assert list(WebhookEvent.objects.values_list("event_id", flat=True)) == [
        hashlib.sha256(body.encode()).hexdigest()
    ]
    assert stock(small) == 8


def test_an_error_is_stored_answered_500_and_retried(client, online_order, small, monkeypatch):
    data = payment_event("payment.captured", payment_entity(online_order))
    failures = ["database went away"]

    def fails_once(*args, **kwargs):
        if failures:
            raise RuntimeError(failures.pop())
        return mark_paid(*args, **kwargs)

    monkeypatch.setattr("payments.services.mark_paid", fails_once)
    response = post_webhook(Client(raise_request_exception=False), data)

    assert response.status_code == 500
    event = WebhookEvent.objects.get()
    assert not event.processed and event.error == "RuntimeError: database went away"
    online_order.refresh_from_db()
    assert online_order.payment_status == "pending" and stock(small) == 10
    # Razorpay delivers the event again later; now it goes through.
    assert post_webhook(client, data).status_code == 200
    event.refresh_from_db()
    assert event.processed and event.error == ""
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[]",
        '{"event": "payment.captured"}',
        '{"payload": {}}',
        '{"event": 7, "payload": {}}',
    ],
)
def test_a_signed_body_that_is_not_an_event_is_400(client, body):
    response = post_webhook(client, None, body=body)

    assert response.status_code == 400 and WebhookEvent.objects.count() == 0


def test_webhook_is_post_only_and_csrf_exempt(online_order):
    strict = Client(enforce_csrf_checks=True)
    data = payment_event("payment.captured", payment_entity(online_order))

    assert strict.get(WEBHOOK_URL).status_code == 405
    assert post_webhook(strict, data).status_code == 200


def test_a_body_that_is_not_utf8_is_400(client):
    response = client.post(
        WEBHOOK_URL,
        data=b"\xff\xfe\x00",
        content_type="application/json",
        HTTP_X_RAZORPAY_SIGNATURE="0" * 64,
    )

    assert response.status_code == 400


def test_a_webhook_naming_another_orders_payment_confirms_nothing(
    client, config, small, razorpay_api
):
    """Even a correctly signed event can't make one payment pay for a second order."""
    from orders.tests.factories import order_for
    from payments.services import ensure_razorpay_order

    first = order_for([(small, 1)], payment_method="razorpay")
    second = order_for([(small, 1)], payment_method="razorpay")
    for order in (first, second):
        ensure_razorpay_order(order)
    mark_paid(first, "pay_Test0000000001", "checkout")
    borrowed = payment_entity(second, payment_id="pay_Test0000000001")

    assert post_webhook(client, payment_event("payment.captured", borrowed)).status_code == 200

    second.refresh_from_db()
    assert second.payment_status == "pending" and second.needs_attention
    assert f"is already recorded on order {first.number}" in second.admin_note
    assert stock(small) == 9
