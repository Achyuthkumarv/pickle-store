"""Order emails: the customer's confirmation, shipped, cancelled and refund notices, and the
owner's new-order alert.

Each function takes an order id, because it runs after the commit (orders.services queues it with
transaction.on_commit), loads the order again and never raises: a mail problem is logged and must
not break a checkout, an admin action or a payment webhook. Links are absolute, built from
settings.SITE_URL. Pattern: https://docs.djangoproject.com/en/5.2/topics/email/
"""

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

from catalog.templatetags.money import rupee
from core.models import SiteConfig

from .models import Order
from .wording import cancellation_note, refund_note

logger = logging.getLogger(__name__)


def absolute_url(path):
    """https://<site>/path for links in emails (settings.SITE_URL, not the request host)."""
    return f"{settings.SITE_URL.rstrip('/')}{path}"


def _one_line(text):
    """Header values must not contain line breaks (BadHeaderError)."""
    return " ".join(str(text).split())


def _context(order, config):
    return {
        "order": order,
        "items": list(order.items.all()),
        "site_config": config,
        "order_url": absolute_url(order.get_absolute_url()),
        "invoice_url": absolute_url(order.get_invoice_url()),
        "shop_url": absolute_url(reverse("catalog:shop")),
        "site_url": absolute_url("/"),
        "contact_url": absolute_url(reverse("core:contact")),
        "whatsapp_link": config.whatsapp_link(
            f"Hi! I have a question about my order {order.number}."
        ),
    }


def _send(subject, template, context, recipient, reply_to=None, html=True):
    text_body = render_to_string(f"emails/{template}.txt", context)
    message = EmailMultiAlternatives(
        _one_line(subject),
        text_body,
        settings.DEFAULT_FROM_EMAIL,
        [recipient],
        reply_to=[reply_to] if reply_to else None,
    )
    if html:
        message.attach_alternative(
            render_to_string(f"emails/{template}.html", context), "text/html"
        )
    message.send()


def send_order_confirmation(order_id):
    """Email the customer that their order is confirmed (text and HTML). True when sent."""
    try:
        order = Order.objects.get(pk=order_id)
        config = SiteConfig.get()
        subject = f"Order {order.number} confirmed | {config.store_name}"
        context = _context(order, config)
        _send(subject, "order_confirmation", context, order.email, config.support_email)
    except Exception:
        logger.exception("Could not send the confirmation email for order %s.", order_id)
        return False
    return True


def send_new_order_alert(order_id):
    """Plain-text alert to the owner: SiteConfig.order_alert_email, else support_email."""
    try:
        order = Order.objects.get(pk=order_id)
        config = SiteConfig.get()
        recipient = config.order_alert_email or config.support_email
        if not recipient:
            logger.warning(
                "Order %s placed; no order alert or support email is configured.", order.number
            )
            return False
        context = _context(order, config)
        context["admin_url"] = absolute_url(reverse("admin:orders_order_change", args=[order.pk]))
        subject = (
            f"New order {order.number}: {rupee(order.total)} ({order.get_payment_method_display()})"
        )
        _send(subject, "new_order_alert", context, recipient, reply_to=order.email, html=False)
    except Exception:
        logger.exception("Could not send the new-order alert for order %s.", order_id)
        return False
    return True


def send_order_shipped(order_id):
    """Tell the customer the order is on its way, with the courier and tracking number."""
    try:
        order = Order.objects.get(pk=order_id)
        config = SiteConfig.get()
        subject = f"Your order {order.number} is on its way | {config.store_name}"
        context = _context(order, config)
        _send(subject, "order_shipped", context, order.email, config.support_email)
    except Exception:
        logger.exception("Could not send the shipped email for order %s.", order_id)
        return False
    return True


def send_order_cancelled(order_id):
    """Tell the customer the order is cancelled, and what happens to their money."""
    try:
        order = Order.objects.get(pk=order_id)
        config = SiteConfig.get()
        subject = f"Order {order.number} cancelled | {config.store_name}"
        context = {**_context(order, config), "money_note": cancellation_note(order)}
        _send(subject, "order_cancelled", context, order.email, config.support_email)
    except Exception:
        logger.exception("Could not send the cancellation email for order %s.", order_id)
        return False
    return True


def send_order_refunded(order_id, amount):
    """Tell the customer about a refund of `amount` rupees (the order keeps its status)."""
    try:
        order = Order.objects.get(pk=order_id)
        config = SiteConfig.get()
        subject = f"Refund for order {order.number} | {config.store_name}"
        context = {
            **_context(order, config),
            "refund_amount": amount,
            "money_note": refund_note(amount),
        }
        _send(subject, "order_refunded", context, order.email, config.support_email)
    except Exception:
        logger.exception("Could not send the refund email for order %s.", order_id)
        return False
    return True
