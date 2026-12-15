"""WhatsApp order updates: queue them with the order change, send them after the commit, retry
temporary failures, follow Meta's delivery reports, and keep customers' replies.

Nothing is sent unless the customer ticked "Send me order updates on WhatsApp" at checkout
(Order.whatsapp_updates) and the store has WhatsApp switched on (SiteConfig) and connected
(settings, notifications.whatsapp.is_configured()). Email always goes as well, so a WhatsApp
message that fails never leaves a customer without the update.

Message templates (created and approved in WhatsApp Manager, category Utility, named
parameters): docs/WHATSAPP_SETUP.md has their exact names and text.
"""

import hashlib
import hmac
import logging
from datetime import UTC, datetime, timedelta
from functools import partial

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from catalog.templatetags.money import rupee
from core.models import SiteConfig
from orders.models import Order
from orders.wording import cancellation_note, payment_line

from . import whatsapp
from .models import WhatsAppMessage, WhatsAppReply

logger = logging.getLogger(__name__)

Kind = WhatsAppMessage.Kind
Status = WhatsAppMessage.Status

# The approved template for each update (docs/WHATSAPP_SETUP.md).
TEMPLATES = {
    Kind.CONFIRMED: "order_confirmed",
    Kind.SHIPPED: "order_shipped",
    Kind.CANCELLED: "order_cancelled",
    Kind.REFUNDED: "order_refunded",
}
MAX_ATTEMPTS = 5
# A message still waiting this long after it was written is picked up by send_due() (normally it
# is sent straight after the commit).
FIRST_TRY_GRACE = timedelta(minutes=1)
# Delivery reports only move forward (a late "delivered" never undoes "read").
PROGRESS = {Status.QUEUED: 0, Status.SENT: 1, Status.DELIVERED: 2, Status.READ: 3}


def is_enabled(config=None):
    """Switched on in Site configuration and connected on the server."""
    config = config if config is not None else SiteConfig.get()
    return bool(config.whatsapp_updates_enabled) and whatsapp.is_configured()


def whatsapp_number(phone):
    """An order's 10-digit Indian mobile number as WhatsApp wants it: 91 then the number."""
    digits = "".join(character for character in str(phone) if character.isdigit())
    return f"91{digits}" if len(digits) == 10 else digits


def order_link(order):
    return settings.SITE_URL.rstrip("/") + order.get_absolute_url()


def parameters_for(order, kind, amount=None):
    """The named parameters of each template (docs/WHATSAPP_SETUP.md lists them)."""
    common = {
        "customer_name": order.first_name or "there",
        "order_number": order.number,
        "order_link": order_link(order),
    }
    if kind == Kind.CONFIRMED:
        return {**common, "order_total": rupee(order.total), "payment": payment_line(order)}
    if kind == Kind.SHIPPED:
        return {
            **common,
            "courier": order.tracking_courier or "our courier",
            "tracking_number": order.tracking_number or "on your order page",
        }
    if kind == Kind.CANCELLED:
        return {**common, "refund_note": cancellation_note(order)}
    return {**common, "refund_amount": rupee(amount)}


# ---------- Sending ----------


def queue_order_update(order, kind, *, key="", amount=None):
    """Record a WhatsApp update for the order (once per order and key) and send it after the
    commit. Call it inside the transaction that changes the order. Returns the message, or None
    when WhatsApp isn't wanted or isn't set up. Never raises: a problem here must not stop the
    order change (it is logged, and the email still goes)."""
    if not order.whatsapp_updates:
        return None
    try:
        if not is_enabled():
            return None
        with transaction.atomic():  # a savepoint: a problem leaves the caller's work intact
            message, created = WhatsAppMessage.objects.get_or_create(
                order=order,
                key=key or kind,
                defaults={
                    "kind": kind,
                    "to": whatsapp_number(order.phone),
                    "template": TEMPLATES[kind],
                    "language": settings.WHATSAPP_TEMPLATE_LANGUAGE,
                    "parameters": parameters_for(order, kind, amount),
                },
            )
    except Exception:
        logger.exception("Could not queue the WhatsApp %s update for order %s.", kind, order.pk)
        return None
    if created:
        transaction.on_commit(partial(send_message, message.pk))
    return message


def send_message(message_id):
    """Send a waiting message now. Returns it (or None). Never raises.

    The row is locked while sending, so the send after the commit and the retry command can't
    both send it. A temporary failure (network, rate limit) leaves it waiting for send_due();
    anything else, or the fifth failure, marks it failed with Meta's reason.
    """
    try:
        with transaction.atomic():
            message = WhatsAppMessage.objects.select_for_update().filter(pk=message_id).first()
            if message is None or message.status != Status.QUEUED:
                return message
            now = timezone.now()
            message.attempts += 1
            message.last_attempt_at = now
            try:
                wamid = whatsapp.send_template(
                    message.to, message.template, message.language, message.parameters
                )
            except whatsapp.WhatsAppError as error:
                message.error_code = error.code
                message.error = str(error)[:2000]
                if not error.retryable or message.attempts >= MAX_ATTEMPTS:
                    message.status = Status.FAILED
                    message.status_changed_at = now
                logger.warning(
                    "WhatsApp %s update for %s not sent (attempt %s): %s",
                    message.kind,
                    message.order_id,
                    message.attempts,
                    error,
                )
            else:
                message.status = Status.SENT
                message.wamid = wamid
                message.sent_at = now
                message.status_changed_at = now
                message.error_code = None
                message.error = ""
            message.save()
        return message
    except Exception:
        logger.exception("Could not send WhatsApp update %s.", message_id)
        return None


def retry_delay(attempts):
    """Wait 1, 2, 4, 8 minutes after the 1st, 2nd, 3rd, 4th failed attempt."""
    return timedelta(minutes=2 ** max(attempts - 1, 0))


def send_due(now=None):
    """Send every waiting message whose (re)try time has come. Returns how many were tried.
    manage.py send_whatsapp_updates runs this (every few minutes, from cron)."""
    now = now or timezone.now()
    due = []
    waiting = WhatsAppMessage.objects.filter(status=Status.QUEUED).order_by("pk")
    for message in waiting.only("pk", "attempts", "last_attempt_at", "created_at"):
        if message.last_attempt_at is None:
            ready = message.created_at <= now - FIRST_TRY_GRACE
        else:
            ready = message.last_attempt_at + retry_delay(message.attempts) <= now
        if ready:
            due.append(message.pk)
    for pk in due:
        send_message(pk)
    return len(due)


def retry_failed(message):
    """Put a failed message back in the queue and send it now (after fixing a template, say)."""
    with transaction.atomic():
        locked = WhatsAppMessage.objects.select_for_update().get(pk=message.pk)
        if locked.status != Status.FAILED:
            return locked
        locked.status = Status.QUEUED
        locked.attempts = 0
        locked.error_code = None
        locked.error = ""
        locked.save(update_fields=["status", "attempts", "error_code", "error"])
    return send_message(message.pk)


# ---------- Meta's webhook: delivery reports and customers' messages ----------


def valid_signature(body, header):
    """X-Hub-Signature-256 is "sha256=" + the HMAC-SHA256 of the raw body, keyed with the app
    secret: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint/
    """
    secret = settings.WHATSAPP_APP_SECRET
    if not secret or not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def process_webhook(payload):
    """Handle one webhook delivery: delivery reports and incoming messages for our number.
    Safe to receive twice (Meta retries)."""
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            number_id = (value.get("metadata") or {}).get("phone_number_id")
            ours = settings.WHATSAPP_PHONE_NUMBER_ID
            if ours and number_id and str(number_id) != str(ours):
                continue  # another number on the same Meta app
            for report in value.get("statuses") or []:
                record_status(report)
            record_replies(value)


def record_status(report):
    """Follow one delivery report: sent, delivered, read, or failed with Meta's error."""
    wamid = report.get("id")
    new = report.get("status")
    if not wamid or not new:
        return False
    with transaction.atomic():
        message = WhatsAppMessage.objects.select_for_update().filter(wamid=wamid).first()
        if message is None or message.status == Status.FAILED:
            return False
        now = timezone.now()
        if new == "failed":
            error = (report.get("errors") or [{}])[0]
            details = (error.get("error_data") or {}).get("details") or ""
            message.status = Status.FAILED
            message.error_code = error.get("code")
            message.error = whatsapp.one_line(
                " ".join(filter(None, [error.get("title") or error.get("message"), details]))
            )[:2000]
        elif new in PROGRESS and PROGRESS[new] > PROGRESS.get(message.status, 0):
            message.status = new
        else:
            return False
        message.status_changed_at = now
        message.save(update_fields=["status", "error_code", "error", "status_changed_at"])
    return True


def _text_of(incoming):
    kind = incoming.get("type", "")
    if kind == "text":
        return (incoming.get("text") or {}).get("body", "")
    if kind == "button":
        return (incoming.get("button") or {}).get("text", "")
    if kind == "reaction":
        return (incoming.get("reaction") or {}).get("emoji", "")
    if kind == "interactive":
        chosen = incoming.get("interactive") or {}
        reply = chosen.get("button_reply") or chosen.get("list_reply") or {}
        return reply.get("title", "")
    caption = (incoming.get(kind) or {}).get("caption", "") if isinstance(kind, str) else ""
    return caption or f"[{kind or 'message'}]"


def _latest_order_for(number):
    """The customer's latest order placed with this WhatsApp number (an Indian mobile)."""
    digits = "".join(character for character in str(number) if character.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) != 10:
        return None
    return Order.objects.filter(phone=digits).order_by("-created_at").first()


def record_replies(value):
    """Keep each message customers sent (once, by its id) and email it to the store."""
    names = {
        contact.get("wa_id"): (contact.get("profile") or {}).get("name", "")
        for contact in value.get("contacts") or []
    }
    for incoming in value.get("messages") or []:
        wamid = incoming.get("id")
        sender = str(incoming.get("from", ""))
        if not wamid or not sender:
            continue
        try:
            sent_at = datetime.fromtimestamp(int(incoming.get("timestamp")), tz=UTC)
        except (TypeError, ValueError, OverflowError):
            sent_at = timezone.now()
        reply, created = WhatsAppReply.objects.get_or_create(
            wamid=wamid,
            defaults={
                "from_number": sender[:20],
                "name": str(names.get(sender, ""))[:200],
                "message_type": str(incoming.get("type", ""))[:30],
                "text": str(_text_of(incoming))[:4000],
                "order": _latest_order_for(sender),
                "sent_at": sent_at,
            },
        )
        if created:
            from .emails import send_reply_to_store

            transaction.on_commit(partial(send_reply_to_store, reply.pk))
