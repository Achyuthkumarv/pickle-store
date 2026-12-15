"""Customers' WhatsApp messages, forwarded to the store by email (the Cloud API number has no
phone app to read them in). Plain text; never raises (called after the commit)."""

import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.urls import reverse

from core.models import SiteConfig
from core.templatetags.phone import format_phone

from .models import WhatsAppReply

logger = logging.getLogger(__name__)


def send_reply_to_store(reply_id):
    """Email one customer message to the store's support (or order alert) address."""
    try:
        reply = WhatsAppReply.objects.select_related("order").get(pk=reply_id)
        config = SiteConfig.get()
        recipient = config.support_email or config.order_alert_email
        if not recipient:
            logger.warning("WhatsApp message %s received; no support email is set.", reply.pk)
            return False
        who = reply.name or format_phone(reply.from_number)
        order = f" about order {reply.order.number}" if reply.order else ""
        site = settings.SITE_URL.rstrip("/")
        lines = [
            f"{who} ({format_phone(reply.from_number)}) sent a WhatsApp message{order}:",
            "",
            reply.text or f"[{reply.message_type}]",
            "",
            "See it in the admin:",
            site + reverse("admin:notifications_whatsappreply_change", args=[reply.pk]),
        ]
        if reply.order:
            lines += [
                "The order:",
                site + reverse("admin:orders_order_change", args=[reply.order.pk]),
            ]
        lines += [
            "",
            "Reply from WhatsApp on your phone (it opens a chat with the customer):",
            f"https://wa.me/{reply.from_number}",
        ]
        subject = " ".join(f"WhatsApp from {who}{order}".split())
        EmailMessage(subject, "\n".join(lines), settings.DEFAULT_FROM_EMAIL, [recipient]).send()
    except Exception:
        logger.exception("Could not email WhatsApp message %s to the store.", reply_id)
        return False
    return True
