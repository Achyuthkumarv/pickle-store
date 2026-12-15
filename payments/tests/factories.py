"""Razorpay entities and webhook events for the tests, in the shapes of Razorpay's documented
samples (https://razorpay.com/docs/webhooks/payloads/payments/ , .../orders/ , .../refunds/), and
helpers to sign them the way Razorpay does (HMAC-SHA256 of the raw body with the secret)."""

import hashlib
import hmac
import json

from django.conf import settings

from payments.client import to_paise

WEBHOOK_URL = "/payments/razorpay/webhook/"
VERIFY_URL = "/payments/razorpay/verify/"


def hmac_hex(secret, message):
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def checkout_signature(razorpay_order_id, payment_id):
    """What Checkout.js hands the handler: HMAC of "order_id|payment_id" with the key secret."""
    return hmac_hex(settings.RAZORPAY_KEY_SECRET, f"{razorpay_order_id}|{payment_id}")


def verify_data(order, payment_id="pay_Test0000000001", signature=None):
    return {
        "razorpay_order_id": order.razorpay_order_id,
        "razorpay_payment_id": payment_id,
        "razorpay_signature": signature or checkout_signature(order.razorpay_order_id, payment_id),
    }


def payment_entity(order, payment_id="pay_Test0000000001", amount=None, status="captured", **extra):
    """A payment entity for the order's Razorpay order (payment.fetch reply, webhook entity)."""
    amount = to_paise(order.total) if amount is None else amount
    failed = status == "failed"
    failure = "Payment was unsuccessful due to a temporary issue."
    return {
        "id": payment_id,
        "entity": "payment",
        "amount": amount,
        "currency": "INR",
        "status": status,
        "order_id": order.razorpay_order_id,
        "invoice_id": None,
        "international": False,
        "method": "upi",
        "amount_refunded": 0,
        "refund_status": None,
        "captured": status == "captured",
        "description": f"Order {order.number}",
        "card_id": None,
        "bank": None,
        "wallet": None,
        "vpa": "failure@razorpay" if failed else "success@razorpay",
        "email": order.email,
        "contact": f"+91{order.phone}",
        "notes": {"order_number": order.number},
        "fee": None if failed else 6,
        "tax": None if failed else 0,
        "error_code": "BAD_REQUEST_ERROR" if failed else None,
        "error_description": failure if failed else None,
        "error_source": "customer" if failed else None,
        "error_step": "payment_authorization" if failed else None,
        "error_reason": "payment_failed" if failed else None,
        "acquirer_data": {"rrn": "527012345678"},
        "created_at": 1758790000,
        **extra,
    }


def event(event_type, payload, contains):
    return {
        "entity": "event",
        "account_id": "acc_Test0000000001",
        "event": event_type,
        "contains": contains,
        "payload": payload,
        "created_at": 1758790005,
    }


def payment_event(event_type, payment):
    """payment.captured, payment.failed or order.paid (which also carries the order entity)."""
    payload = {"payment": {"entity": payment}}
    if event_type != "order.paid":
        return event(event_type, payload, ["payment"])
    payload["order"] = {
        "entity": {
            "id": payment["order_id"],
            "entity": "order",
            "amount": payment["amount"],
            "amount_paid": payment["amount"],
            "amount_due": 0,
            "currency": "INR",
            "receipt": payment["notes"].get("order_number"),
            "offer_id": None,
            "status": "paid",
            "attempts": 1,
            "notes": [],
            "created_at": 1758789990,
        }
    }
    return event(event_type, payload, ["payment", "order"])


def refund_entity(refund_id, payment_id, amount, status="processed"):
    return {
        "id": refund_id,
        "entity": "refund",
        "amount": amount,
        "currency": "INR",
        "payment_id": payment_id,
        "notes": {"comment": "Refunded from the Razorpay dashboard"},
        "receipt": None,
        "acquirer_data": {"arn": None},
        "created_at": 1758791000,
        "batch_id": None,
        "status": status,
        "speed_processed": "normal",
        "speed_requested": "normal",
    }


def refund_event(
    refund_id,
    payment_id,
    amount,
    amount_refunded=None,
    event_type="refund.processed",
    order_id=None,
):
    """refund.processed (or refund.failed). amount_refunded is the payment's total refunded, and
    order_id its Razorpay order; the payment entity is left out when both are None (Razorpay's
    real events carry the whole payment entity)."""
    status = "failed" if event_type == "refund.failed" else "processed"
    payload = {"refund": {"entity": refund_entity(refund_id, payment_id, amount, status)}}
    if amount_refunded is not None or order_id is not None:
        payment = {"id": payment_id, "entity": "payment", "status": "refunded"}
        if amount_refunded is not None:
            payment["amount_refunded"] = amount_refunded
            payment["refund_status"] = "partial"
        if order_id is not None:
            payment["order_id"] = order_id
        payload["payment"] = {"entity": payment}
    return event(event_type, payload, ["refund", "payment"])


def post_webhook(client, data, event_id="evt_Test0000000001", signature=None, body=None):
    """POST an event the way Razorpay does: raw JSON body, X-Razorpay-Signature over exactly those
    bytes with the webhook secret, and X-Razorpay-Event-Id (left out when event_id is None)."""
    body = json.dumps(data) if body is None else body
    headers = {
        "HTTP_X_RAZORPAY_SIGNATURE": (
            hmac_hex(settings.RAZORPAY_WEBHOOK_SECRET, body) if signature is None else signature
        )
    }
    if event_id is not None:
        headers["HTTP_X_RAZORPAY_EVENT_ID"] = event_id
    return client.post(WEBHOOK_URL, data=body, content_type="application/json", **headers)
