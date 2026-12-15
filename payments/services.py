"""Razorpay payments for online orders: the Razorpay order behind the pay page, the checkout
signature and payment check, webhooks and refunds.

The flow (Standard Checkout with a handler plus webhooks):
https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
1. The pay page calls ensure_razorpay_order(): one Razorpay order per store order, for the order
   total in paise, with the order number as its receipt.
2. Checkout.js takes the payment. Its handler posts razorpay_order_id, razorpay_payment_id and
   razorpay_signature to payments:razorpay_verify, which checks the signature
   (verify_checkout_signature) and then calls confirm_checkout_payment(): the payment is fetched
   once more (its order, status and amount) before orders.services.mark_paid().
3. Razorpay's webhook (payments:razorpay_webhook) reports the same payment on its own:
   process_webhook_event() stores each event once (WebhookEvent) and calls mark_paid() too.
   mark_paid() confirms an order exactly once, so whichever of the two arrives second changes
   nothing.
4. reconcile_order() asks Razorpay directly when neither report arrived (a revisit of the pay
   page, and expire_pending_orders before it cancels anything).
5. refund_order() refunds through the SDK, and the refund.processed webhook reports every refund;
   orders.services.record_refund() counts each refund once.

Every SDK call goes through get_client() (tests patch payments.services.get_client), and every
SDK or network failure becomes a PaymentGatewayError. Rupees become paise only through
payments.client.to_paise(). Locks, in this order: a WebhookEvent row, then the order row, then
whatever orders.services locks after it (sizes, coupon, cart).
"""

import hashlib
import logging
import re
from dataclasses import dataclass
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction
from razorpay.errors import BadRequestError, GatewayError, ServerError, SignatureVerificationError

from catalog.templatetags.money import rupee
from orders.models import Order, OrderStatus, PaymentMethod, PaymentStatus
from orders.services import (
    REFUND_REPORTED,
    REFUND_REQUESTED,
    flag_for_attention,
    hold_payment,
    mark_paid,
    mark_payment_failed,
    record_refund,
    record_refund_before_payment,
)

from .client import from_paise, get_client, to_paise
from .models import WebhookEvent

logger = logging.getLogger(__name__)

# The three fields Checkout.js hands its handler, posted to payments:razorpay_verify.
CHECKOUT_FIELDS = ("razorpay_order_id", "razorpay_payment_id", "razorpay_signature")
# The brand green (--green in static/css/main.css) for the Checkout.js theme.
BRAND_COLOUR = "#3F6B2F"
# Razorpay couldn't be asked: a 5xx (the SDK raises GatewayError or ServerError), or requests
# failing to connect, timing out or reading an unreadable reply. razorpay/errors.py and
# razorpay/client.py in 2.0.1. A 4xx is BadRequestError: Razorpay answered, and said no.
UNREACHABLE = (GatewayError, ServerError, requests.exceptions.RequestException)
GATEWAY_ERRORS = (BadRequestError, *UNREACHABLE)
# WebhookEvent.error of an event stored without effect (IgnoredEvent).
IGNORED = "Ignored: "
# Message tag (extra_tags) of the "couldn't verify that payment" message: the pay page then shows
# the Pay button less prominently and doesn't open Checkout by itself.
UNVERIFIED_TAG = "pay-unverified"
# Razorpay ids: order_Tg2yk3zjjpkrCR, pay_..., rfnd_... (the Order fields hold 40 characters).
RAZORPAY_ID = re.compile(r"[A-Za-z0-9_]{1,40}")
# Signatures are HMAC-SHA256 hex digests (razorpay/utility/utility.py). Anything else can't match,
# and hmac.compare_digest() raises TypeError for non-ASCII text, so it is refused up front.
SIGNATURE = re.compile(r"[0-9a-f]{64}")
# Checkout outcomes (CheckoutResult.outcome): paid; failed at Razorpay; held (Razorpay didn't
# vouch for it: the order waits, flagged); unverified (the payment belongs to another order).
PAID, FAILED, HELD, UNVERIFIED = "paid", "failed", "held", "unverified"


class PaymentError(Exception):
    """A payment operation that can't go ahead. str(error) is a sentence for staff."""


class PaymentGatewayError(PaymentError):
    """Razorpay couldn't be reached or refused the request, or the Razorpay keys are not set."""


class RefundError(PaymentError):
    """The refund isn't allowed: nothing paid online, already refunded, or too large an amount."""


def _is_razorpay_id(value):
    return isinstance(value, str) and RAZORPAY_ID.fullmatch(value) is not None


def _is_paise(value):
    return type(value) is int and value >= 0


def _require_keys():
    if not (settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET):
        raise PaymentGatewayError(
            "Online payment is not set up: RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are empty."
        )


# ---------- The pay page ----------


def ensure_razorpay_order(order):
    """The id of the Razorpay order for this store order, created on first use. Returns a str.

    The order row is locked while the Razorpay order is created, so two pay-page loads at the same
    moment make one Razorpay order; a store order that has one never gets a second (that could
    take two payments for one order). Order create API:
    client.order.create({"amount": paise, "currency": "INR", "receipt": ..., "notes": {...}})
    https://razorpay.com/docs/api/orders/create/ . The receipt is the order number. Razorpay
    documents a second order with the same receipt as refused ("Duplicate request"); if that
    happens (say an earlier attempt created the order but couldn't save its id), the existing
    Razorpay order is looked up by receipt (https://razorpay.com/docs/api/orders/fetch-all/) and
    reused when it is unpaid and for the same amount. (Test mode accepted a second order with the
    same receipt on 2026-09-25, so the row lock and the saved id, not the receipt, are what keep
    it to one Razorpay order.) Raises PaymentGatewayError.
    """
    if order.razorpay_order_id:
        return order.razorpay_order_id
    _require_keys()
    client = get_client()
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not locked.razorpay_order_id:
            locked.razorpay_order_id = _create_razorpay_order(client, locked)
            locked.save(update_fields=["razorpay_order_id"])
    order.razorpay_order_id = locked.razorpay_order_id
    return order.razorpay_order_id


def _create_razorpay_order(client, order):
    amount = to_paise(order.total)
    data = {
        "amount": amount,
        "currency": "INR",
        "receipt": order.number,
        "notes": {"order_number": order.number, "email": order.email},
    }
    try:
        created = client.order.create(data)
    except BadRequestError as error:
        if not _is_duplicate_receipt(error):
            raise PaymentGatewayError(f"Razorpay refused to create the order: {error}") from error
        created = _unpaid_order_with_receipt(client, order, amount)
    except GATEWAY_ERRORS as error:
        raise PaymentGatewayError(f"Couldn't create the Razorpay order: {error!r}") from error
    if not isinstance(created, dict) or not _is_razorpay_id(created.get("id")):
        raise PaymentGatewayError(f"Unexpected reply from Razorpay: {created!r}")
    if created.get("amount") != amount:
        raise PaymentGatewayError(
            f"Razorpay order {created['id']} is for {created.get('amount')!r} paise, not {amount}."
        )
    return created["id"]


def _is_duplicate_receipt(error):
    text = str(error).lower()
    return "duplicate" in text or ("receipt" in text and "already" in text)


def _unpaid_order_with_receipt(client, order, amount):
    try:
        found = client.order.all({"receipt": order.number})
    except GATEWAY_ERRORS as error:
        raise PaymentGatewayError(f"Couldn't look up Razorpay orders: {error!r}") from error
    items = found.get("items") if isinstance(found, dict) else None
    usable = [
        item
        for item in items or []
        if isinstance(item, dict)
        and _is_razorpay_id(item.get("id"))
        and item.get("receipt") == order.number
        and item.get("amount") == amount
        and item.get("currency") == "INR"
        and item.get("status") in {"created", "attempted"}
        and not Order.objects.filter(razorpay_order_id=item["id"]).exists()
    ]
    if not usable:
        raise PaymentGatewayError(
            f"Razorpay already has an order with receipt {order.number} and none can be reused."
        )
    newest = max(usable, key=lambda item: item.get("created_at") or 0)
    logger.warning("Reusing Razorpay order %s for %s (same receipt).", newest["id"], order)
    return newest


def checkout_options(order, razorpay_order_id, config, image_url=""):
    """The Checkout.js options for the pay page, which passes them on with json_script.

    Only the key id reaches the page. `amount` is the Razorpay order's amount in paise (it must
    match exactly); the page adds `handler` and `modal.ondismiss`, which are functions.
    `image_url`: an absolute URL for the "image" option, "Link to an image (usually your business
    logo) shown on the Checkout form" (left out when empty).
    https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
    https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/
    """
    options = {
        "key": settings.RAZORPAY_KEY_ID,
        "amount": to_paise(order.total),
        "currency": "INR",
        "name": config.store_name,
        "description": f"Order {order.number}",
        "order_id": razorpay_order_id,
        # "+{country code}{phone number}": https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
        "prefill": {"name": order.full_name, "email": order.email, "contact": f"+91{order.phone}"},
        "notes": {"order_number": order.number},
        "theme": {"color": BRAND_COLOUR},
    }
    if image_url:
        options["image"] = image_url
    return options


# ---------- Signatures ----------


def verify_checkout_signature(params):
    """True when razorpay_signature is Razorpay's signature of razorpay_order_id and
    razorpay_payment_id (HMAC-SHA256 with our key secret), else False.

    client.utility.verify_payment_signature({...}) returns True or raises
    SignatureVerificationError: razorpay/utility/utility.py in 2.0.1. Missing or malformed fields
    and an unset key secret (anyone could sign with an empty key) are False without a check.
    """
    values = {name: str(params.get(name) or "") for name in CHECKOUT_FIELDS}
    if not settings.RAZORPAY_KEY_SECRET:
        logger.error("RAZORPAY_KEY_SECRET is not set: can't verify a checkout payment.")
        return False
    if not (
        _is_razorpay_id(values["razorpay_order_id"])
        and _is_razorpay_id(values["razorpay_payment_id"])
        and SIGNATURE.fullmatch(values["razorpay_signature"])
    ):
        return False
    try:
        return get_client().utility.verify_payment_signature(values) is True
    except SignatureVerificationError:
        return False


def verify_webhook_signature(body_str, signature):
    """True when `signature` (the X-Razorpay-Signature header) is the HMAC-SHA256 of the raw
    request body with RAZORPAY_WEBHOOK_SECRET, else False.

    body_str must be the raw body decoded to str, never JSON parsed and serialised again:
    https://razorpay.com/docs/webhooks/validate-test/ . An unset webhook secret refuses everything.
    """
    secret = settings.RAZORPAY_WEBHOOK_SECRET
    if not secret:
        logger.error("RAZORPAY_WEBHOOK_SECRET is not set: refusing a Razorpay webhook.")
        return False
    if not isinstance(signature, str) or not SIGNATURE.fullmatch(signature):
        return False
    try:
        return get_client().utility.verify_webhook_signature(body_str, signature, secret) is True
    except SignatureVerificationError:
        return False


# ---------- Checkout ----------


@dataclass(frozen=True)
class CheckoutResult:
    order: Order
    outcome: str  # PAID, FAILED, HELD or UNVERIFIED
    reason: str = ""  # Razorpay's words for a failed payment


def confirm_checkout_payment(order, payment_id):
    """After a verified checkout signature: check the payment with Razorpay, then mark the order
    paid. Returns a CheckoutResult.

    The payment is fetched (client.payment.fetch(payment_id),
    https://razorpay.com/docs/api/payments/fetch-with-id/) as a second check on the signature:
    - captured or authorized, for this order's Razorpay order: mark_paid() (PAID); an amount
      other than the order total is still paid (money was taken) but flagged for a person;
    - failed: noted with mark_payment_failed() and not paid (FAILED), so the customer can retry;
    - for another Razorpay order: not paid, flagged, and the order stays payable (UNVERIFIED);
    - Razorpay answers 4xx (e.g. "The id provided does not exist"), sends something unreadable
      as a success, or reports another state: held (hold_payment(): not paid, no stock, no email,
      flagged; HELD). A genuine capture is still confirmed by the webhook;
    - Razorpay unreachable (connection error, timeout, 5xx): paid on the verified signature,
      with a warning in the log; the webhook reports the payment again anyway.
    """
    try:
        payment = get_client().payment.fetch(payment_id)
    except BadRequestError as error:
        return _held(order, payment_id, f'Razorpay answered "{error}" when asked about it.')
    except UNREACHABLE as error:
        logger.warning(
            "Couldn't fetch payment %s of %s to double-check it (%r); marking it paid on its "
            "verified signature.",
            payment_id,
            order,
            error,
        )
        return CheckoutResult(mark_paid(order, payment_id, "checkout"), PAID)
    if not isinstance(payment, dict):
        return _held(order, payment_id, f"Razorpay's reply wasn't a payment: {payment!r:.100}")
    if payment.get("order_id") != order.razorpay_order_id:
        line = (
            f"Payment {payment_id} belongs to Razorpay order {payment.get('order_id')}, not "
            f"{order.razorpay_order_id}, so it was not marked paid. Check the Razorpay dashboard."
        )
        return CheckoutResult(flag_for_attention(order, line), UNVERIFIED)
    status = payment.get("status")
    if status == "failed":
        reason = " ".join(str(payment.get("error_description") or "").split())
        mark_payment_failed(order, f"{reason} ({payment_id})" if reason else payment_id)
        return CheckoutResult(order, FAILED, reason)
    if status not in {"captured", "authorized"}:
        return _held(order, payment_id, f"Razorpay has it as {status!r}, not captured.")
    with transaction.atomic():
        problem = amount_problem(order, payment)
        if problem:
            flag_for_attention(order, problem)
        order = mark_paid(order, payment_id, "checkout")
    return CheckoutResult(order, PAID if order.payment_status == PaymentStatus.PAID else HELD)


def _held(order, payment_id, reason):
    order = hold_payment(order, payment_id, reason)
    return CheckoutResult(order, PAID if order.payment_status == PaymentStatus.PAID else HELD)


def reconcile_order(order, timeout=None):
    """Ask Razorpay whether an order still waiting for its payment was paid after all, and mark
    it paid (once) if so. True when it was paid. Raises PaymentGatewayError.

    For when neither the checkout handler nor the webhook got through, e.g. the customer closed
    the tab during Checkout's "Payment Successful" countdown and the webhook is late or not set
    up, and for a held order (hold_payment()) whose payment Razorpay has captured since. "For
    business-critical, synchronous use cases, you may choose to poll our payment APIs as well":
    https://razorpay.com/docs/webhooks/best-practices/ . Uses client.order.payments(id)
    (https://razorpay.com/docs/api/orders/fetch-payments/); a captured or authorized payment is
    marked paid like the webhook would (a different amount is flagged). `timeout` (seconds) is
    passed on to requests for a quick check.
    """
    waiting = (
        order.payment_method == PaymentMethod.RAZORPAY
        and order.status == OrderStatus.PENDING_PAYMENT
    )
    if not order.razorpay_order_id or not waiting:
        return False
    _require_keys()
    options = {"timeout": timeout} if timeout else {}
    try:
        found = get_client().order.payments(order.razorpay_order_id, **options)
    except GATEWAY_ERRORS as error:
        raise PaymentGatewayError(f"Couldn't check the payments of {order}: {error!r}") from error
    items = found.get("items") if isinstance(found, dict) else None
    payment = next(
        (
            item
            for item in items or []
            if isinstance(item, dict)
            and item.get("status") in {"captured", "authorized"}
            and item.get("order_id") == order.razorpay_order_id
            and _is_razorpay_id(item.get("id"))
        ),
        None,
    )
    if payment is None:
        return False
    logger.warning("%s was paid (%s) without a checkout or webhook report.", order, payment["id"])
    with transaction.atomic():
        problem = amount_problem(order, payment)
        if problem:
            flag_for_attention(order, problem)
        mark_paid(order, payment["id"], "payment check")
    return True


def amount_problem(order, payment):
    """ "" when a Razorpay payment entity is for exactly the order total in INR, else a note for
    admin_note (the same words from the checkout check and the webhook, so it is noted once)."""
    amount, currency = payment.get("amount"), payment.get("currency")
    if currency == "INR" and amount == to_paise(order.total):
        return ""
    paid = rupee(from_paise(amount)) if currency == "INR" and _is_paise(amount) else None
    paid = paid or f"{amount!r} {currency!r}"
    return (
        f"Payment {payment.get('id')} was for {paid}, but the order total is "
        f"{rupee(order.total)}: amount mismatch. Check it in the Razorpay dashboard."
    )


# ---------- Webhooks ----------


def webhook_event_id(header, body_str):
    """The X-Razorpay-Event-Id header ("unique per event", the dedupe key:
    https://razorpay.com/docs/webhooks/best-practices/), or the SHA-256 of the body when the
    header is missing or unusable (it isn't covered by the signature)."""
    header = (header or "").strip()
    if header and len(header) <= 64 and header.isascii() and header.isprintable():
        return header
    return hashlib.sha256(body_str.encode("utf-8")).hexdigest()


class IgnoredEvent(Exception):
    """A verified event that can't be applied (it matches no store order, or its entity is
    unusable). It is stored with the reason and answered 200: another delivery wouldn't help, and
    Razorpay disables a webhook that keeps failing for 24 hours
    (https://razorpay.com/docs/webhooks/best-practices/)."""


def process_webhook_event(event_id, event_type, event):
    """Store a verified webhook event and act on it, once per event id. Returns the WebhookEvent.

    event is the whole parsed body ({"event": ..., "payload": {...}, ...}); it is stored as the
    WebhookEvent payload. Razorpay delivers at least once and retries for 24 hours until it gets a
    2xx, so an event already processed is skipped, and two deliveries at once are serialised by
    the WebhookEvent row lock. Events used: payment.captured and order.paid (both fire on capture,
    handled the same way), payment.failed, refund.processed and refund.failed
    (https://razorpay.com/docs/webhooks/payloads/payments/ , .../orders/ , .../refunds/). Other
    events are stored and ignored. An event that can't be applied (IgnoredEvent) is stored as
    processed with the reason in WebhookEvent.error ("Ignored: ..."). Any other exception is
    stored in WebhookEvent.error and raised again, so the view answers 500 and Razorpay delivers
    the event again later.
    """
    record, _ = WebhookEvent.objects.get_or_create(
        event_id=event_id, defaults={"event_type": event_type[:64], "payload": event}
    )
    if record.processed:
        return record
    try:
        with transaction.atomic():
            record = WebhookEvent.objects.select_for_update().get(pk=record.pk)
            if record.processed:
                return record
            record.error = ""
            handler = WEBHOOK_HANDLERS.get(event_type)
            if handler is not None:
                try:
                    with transaction.atomic():  # an ignored event leaves nothing half done
                        handler(event)
                except IgnoredEvent as ignored:
                    logger.warning("Razorpay %s %s ignored: %s", event_type, event_id, ignored)
                    record.error = f"{IGNORED}{ignored}"
            record.processed = True
            record.save(update_fields=["processed", "error"])
    except Exception as error:
        WebhookEvent.objects.filter(pk=record.pk).update(error=f"{type(error).__name__}: {error}")
        raise
    return record


def _entity(event, name):
    """event["payload"][name]["entity"], or {} when the event carries none."""
    try:
        entity = event["payload"][name]["entity"]
    except (KeyError, TypeError):
        return {}
    return entity if isinstance(entity, dict) else {}


def _order_for_razorpay_order(razorpay_order_id):
    if not _is_razorpay_id(razorpay_order_id):
        return None
    return Order.objects.filter(razorpay_order_id=razorpay_order_id).order_by("pk").first()


def _order_paid_by(payment):
    """The store order a payment entity is for: the one whose razorpay_order_id is the entity's
    order_id (so the two always match). Raises IgnoredEvent when there is none."""
    order = _order_for_razorpay_order(payment.get("order_id"))
    if order is None or not _is_razorpay_id(payment.get("id")):
        raise IgnoredEvent(
            f"payment {payment.get('id')} of Razorpay order {payment.get('order_id')} matches no "
            "store order"
        )
    return order


def _on_capture(event):
    """payment.captured and order.paid: mark the order paid (once). Money was taken, so a payment
    for another amount is still recorded, and flagged for a person. A refund of this payment that
    arrived earlier and couldn't be matched then is applied first (a full one cancels the order
    instead of confirming it); a refunded order stays as it is."""
    payment = _entity(event, "payment")
    order = _order_paid_by(payment)
    waiting = list(
        WebhookEvent.objects.select_for_update()
        .filter(
            event_type="refund.processed",
            error__startswith=IGNORED,
            payload__payload__refund__entity__payment_id=payment["id"],
        )
        .order_by("pk")
    )
    for early in waiting:
        _apply_refund(order, _refund_entity(early.payload), _entity(early.payload, "payment"))
        early.error = ""
        early.save(update_fields=["error"])
    order.refresh_from_db()
    problem = amount_problem(order, payment)
    if problem:
        flag_for_attention(order, problem)
    mark_paid(order, payment["id"], "webhook")


def _payment_failed(event):
    """payment.failed: noted on an order still waiting for its payment; never touches a paid one
    (mark_payment_failed() checks). The customer can try again."""
    payment = _entity(event, "payment")
    order = _order_paid_by(payment)
    reason = " ".join(str(payment.get("error_description") or "").split())
    mark_payment_failed(order, f"{reason} ({payment['id']})" if reason else payment["id"])


def _refund_entity(event):
    refund = _entity(event, "refund")
    if not (
        _is_razorpay_id(refund.get("id"))
        and _is_razorpay_id(refund.get("payment_id"))
        and _is_paise(refund.get("amount"))
    ):
        raise IgnoredEvent(f"{event.get('event')} without a usable refund entity: {refund!r}")
    return refund


def _order_refunded_by(refund, payment):
    """The store order a refund is for: by the payment id recorded on it, else (the payment not
    recorded yet) by the payment entity's order_id. Raises IgnoredEvent when there is none."""
    order = Order.objects.filter(razorpay_payment_id=refund["payment_id"]).order_by("pk").first()
    if order is None and payment.get("id") == refund["payment_id"]:
        order = _order_for_razorpay_order(payment.get("order_id"))
    if order is None:
        raise IgnoredEvent(
            f"refund {refund['id']} of payment {refund['payment_id']} matches no store order"
        )
    return order


def _apply_refund(order, refund, payment):
    """Count a reported refund on the order. The payment entity's amount_refunded (the total
    refunded at Razorpay) is what refunded_amount is brought up to. When the payment itself
    isn't recorded yet (this refund arrived first): a full refund records payment and refund and
    cancels a waiting order without confirming it; a partial one confirms the payment
    (mark_paid) and then counts the refund."""
    total = payment.get("amount_refunded") if payment.get("id") == refund["payment_id"] else None
    refunded_in_total = from_paise(total) if _is_paise(total) else None
    amount = from_paise(refund["amount"])
    if order.payment_status not in {PaymentStatus.PAID, PaymentStatus.REFUNDED}:
        refunded = max(refunded_in_total or amount, amount)
        if refunded >= order.total:
            record_refund_before_payment(order, refund["payment_id"], refund["id"], refunded)
            return
        if payment.get("id") == refund["payment_id"]:
            problem = amount_problem(order, payment)
            if problem:
                flag_for_attention(order, problem)
        order = mark_paid(order, refund["payment_id"], "webhook")
        if order.payment_status != PaymentStatus.PAID:
            return  # not recorded (e.g. the payment is another order's): flagged by mark_paid()
    record_refund(
        order,
        refund["id"],
        amount,
        source=REFUND_REPORTED,
        refunded_in_total=refunded_in_total,
    )


def _refund_processed(event):
    """refund.processed: counts a refund made in the Razorpay dashboard with the same rules as
    refund_order(), and only notes one already counted; also when it arrives before the payment
    was recorded (_apply_refund). A refund that matches no order is stored as ignored, and applied
    if payment.captured for its payment comes later (_on_capture)."""
    refund = _refund_entity(event)
    payment = _entity(event, "payment")
    _apply_refund(_order_refunded_by(refund, payment), refund, payment)


def _refund_failed(event):
    """refund.failed: the customer didn't get the money back; flag the order for a person (the
    amounts stay as they are until someone looks)."""
    refund = _refund_entity(event)
    order = _order_refunded_by(refund, _entity(event, "payment"))
    flag_for_attention(
        order,
        f"Refund {refund['id']} of {rupee(from_paise(refund['amount']))} failed at Razorpay. "
        "Check the Razorpay dashboard and refund the customer again.",
    )


WEBHOOK_HANDLERS = {
    "payment.captured": _on_capture,
    "order.paid": _on_capture,
    "payment.failed": _payment_failed,
    "refund.processed": _refund_processed,
    "refund.failed": _refund_failed,
}


# ---------- Refunds ----------


def refund_order(order, amount=None, by=None, reason=""):
    """Refund an online payment through Razorpay, in full (amount=None: whatever is left) or in
    part (amount in rupees). Returns Razorpay's refund entity (a dict).

    Allowed only for a payment_status "paid" order with a razorpay_payment_id, and never for more
    than Order.refundable_amount (the total less earlier refunds). Normal Refund API:
    client.payment.refund(payment_id, {"speed": "normal", "notes": {...}, "amount": paise}),
    with "amount" left out for a full refund of an untouched payment:
    https://razorpay.com/docs/api/refunds/create-normal/ . The X-Refund-Idempotency header
    (https://razorpay.com/docs/api/refunds/normal-refunds-idempotent/) is built from the payment,
    what was refunded before and the amount, so retrying after a timeout returns the same refund
    instead of paying out twice; the request body stays the same for a retry (the reason is only
    kept in admin_note). The order row stays locked during the call, so two clicks can't both
    refund. orders.services.record_refund() then counts it: a full refund of a confirmed or
    processing order cancels it and puts the stock back, a shipped or delivered order keeps its
    status, and a partial refund keeps the payment "paid".

    Raises RefundError when the refund isn't allowed and PaymentGatewayError when Razorpay can't be
    reached or refuses it (nothing is recorded then; after a timeout the refund may still have been
    made, and the refund.processed webhook will record it).
    """
    if amount is not None:
        if isinstance(amount, float):
            raise TypeError("Money is a Decimal, never a float.")
        amount = from_paise(to_paise(Decimal(amount)))
    _require_keys()
    client = get_client()
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        balance = locked.refundable_amount
        online = locked.payment_method == PaymentMethod.RAZORPAY and locked.razorpay_payment_id
        if online and (locked.payment_status == PaymentStatus.REFUNDED or balance <= 0):
            raise RefundError(f"Order {locked.number} has been refunded in full already.")
        if not online or locked.payment_status != PaymentStatus.PAID:
            raise RefundError(f"Order {locked.number} has no online payment to refund.")
        if amount is not None and amount <= 0:
            raise RefundError("The refund amount must be more than ₹0.")
        if amount is not None and amount > balance:
            raise RefundError(
                f"You can refund at most {rupee(balance)} on order {locked.number} "
                f"({rupee(locked.refunded_amount)} of {rupee(locked.total)} refunded so far)."
            )
        data = {"speed": "normal", "notes": {"order_number": locked.number}}
        if amount is not None or locked.refunded_amount > 0:
            data["amount"] = to_paise(amount if amount is not None else balance)
        key = (
            f"{locked.razorpay_payment_id}-{to_paise(locked.refunded_amount)}-"
            f"{data.get('amount', 'full')}"
        )
        try:
            refund = client.payment.refund(
                locked.razorpay_payment_id, data, headers={"X-Refund-Idempotency": key}
            )
        except BadRequestError as error:
            raise PaymentGatewayError(f"Razorpay refused the refund: {error}") from error
        except GATEWAY_ERRORS as error:
            raise PaymentGatewayError(
                "Razorpay didn't answer, so the refund may or may not have been made. Wait a few "
                "minutes and reload the order: if no refund shows there, try again (Razorpay "
                f"doesn't repeat a refund it already made for the same request). Details: {error!r}"
            ) from error
        if not (
            isinstance(refund, dict)
            and _is_razorpay_id(refund.get("id"))
            and _is_paise(refund.get("amount"))
        ):
            raise PaymentGatewayError(f"Unexpected reply from Razorpay: {refund!r}")
        record_refund(
            locked,
            refund["id"],
            from_paise(refund["amount"]),
            source=REFUND_REQUESTED,
            by=by,
            reason=reason,
        )
    order.refresh_from_db()
    return refund
