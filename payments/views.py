"""Razorpay endpoints: the checkout verify POST from the pay page, and the webhook.

Standard Checkout: the handler on our pay page posts the three razorpay_* fields here (a normal,
CSRF-protected same-site POST), and Razorpay's webhook confirms payments on its own. Either path
marks the order paid through orders.services.mark_paid(), which does it once.
https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
https://razorpay.com/docs/webhooks/validate-test/ , https://razorpay.com/docs/webhooks/best-practices/
"""

import json
import logging

from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from orders.models import Order, OrderStatus

from . import services

logger = logging.getLogger(__name__)

# After a bad signature (or a payment of another order): the order stays payable, the Pay button
# is shown less prominently and Checkout doesn't open by itself (services.UNVERIFIED_TAG).
UNVERIFIED_MESSAGE = (
    "We couldn't verify that payment. If money was deducted, it will be confirmed or refunded "
    "automatically — contact us before paying again."
)
PAID_AFTER_CANCEL_MESSAGE = (
    "We received your payment, but this order had already been cancelled. We'll contact you "
    "to send your order or refund the payment."
)


@require_POST
def razorpay_verify(request):
    """Checkout.js handler result: verify the signature, check the payment, mark the order paid.

    Paid: the order page with ?placed=1. Bad signature, or a payment of another order: a neutral
    message and back to the pay page, the order unchanged. Failed at Razorpay: a message and back
    to the pay page to try again. Held (Razorpay didn't vouch for the payment): the order page,
    which says the payment is being confirmed and shows no Pay button.
    """
    params = {name: request.POST.get(name, "").strip() for name in services.CHECKOUT_FIELDS}
    razorpay_order_id = params["razorpay_order_id"]
    if not services.RAZORPAY_ID.fullmatch(razorpay_order_id):
        raise Http404("No such payment.")
    order = Order.objects.filter(razorpay_order_id=razorpay_order_id).order_by("pk").first()
    if order is None:
        raise Http404("No such payment.")
    if not services.verify_checkout_signature(params):
        logger.warning("Checkout signature did not verify for %s (%s).", order, razorpay_order_id)
        messages.warning(request, UNVERIFIED_MESSAGE, extra_tags=services.UNVERIFIED_TAG)
        return redirect(order.get_pay_url())
    result = services.confirm_checkout_payment(order, params["razorpay_payment_id"])
    order = result.order
    if result.outcome == services.FAILED:
        reason = f" ({result.reason})" if result.reason else ""
        messages.error(request, f"Your payment didn't go through{reason}. Please try again.")
        return redirect(order.get_pay_url())
    if result.outcome == services.UNVERIFIED or (
        result.outcome == services.HELD and order.can_retry_payment  # couldn't be held
    ):
        messages.warning(request, UNVERIFIED_MESSAGE, extra_tags=services.UNVERIFIED_TAG)
        return redirect(order.get_pay_url())
    if result.outcome == services.HELD:
        return redirect(order)  # the order page explains, without a Pay button
    if order.status == OrderStatus.CANCELLED:
        messages.warning(request, PAID_AFTER_CANCEL_MESSAGE)
        return redirect(order)
    return redirect(f"{order.get_absolute_url()}?placed=1")


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    """Razorpay's webhook: 400 unless the raw body carries a valid X-Razorpay-Signature, then the
    event is stored and handled once (services.process_webhook_event) and answered 200.

    The signature is checked on the raw body before it is parsed, and the body is never
    serialised again. Deduplicated on X-Razorpay-Event-Id. An exception while handling the event
    is a 500, so Razorpay delivers it again (it retries for 24 hours).
    """
    try:
        body = request.body.decode("utf-8")
    except UnicodeDecodeError:
        return HttpResponseBadRequest()
    if not services.verify_webhook_signature(body, request.headers.get("X-Razorpay-Signature")):
        logger.warning("Refused a Razorpay webhook with a missing or wrong signature.")
        return HttpResponseBadRequest()
    try:
        event = json.loads(body)
        event_type = event["event"]
        event["payload"]  # noqa: B018 (every event has one)
    except (ValueError, KeyError, TypeError):
        logger.error("Refused a signed Razorpay webhook that isn't an event: %.200s", body)
        return HttpResponseBadRequest()
    if not isinstance(event_type, str) or not event_type:
        return HttpResponseBadRequest()
    event_id = services.webhook_event_id(request.headers.get("X-Razorpay-Event-Id"), body)
    record = services.process_webhook_event(event_id, event_type, event)
    logger.info("Razorpay webhook %s %s processed.", event_type, record.event_id)
    return HttpResponse(status=200)
