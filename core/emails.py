"""Emails sent by the core app. Pattern from https://docs.djangoproject.com/en/5.2/topics/email/"""

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from .models import SiteConfig

logger = logging.getLogger(__name__)


def send_contact_notification(contact):
    """Email a saved contact-form message to the store. Returns True when an email was sent.

    The message is already stored in the database (and visible in admin), so a missing
    recipient or an SMTP failure is logged instead of being shown to the visitor.
    """
    config = SiteConfig.get()
    recipient = config.support_email or config.order_alert_email
    if not recipient:
        logger.warning("Contact message %s saved; no support email is configured.", contact.pk)
        return False

    context = {"contact": contact, "site_config": config}
    sender_name = " ".join(contact.name.split())  # header values must not contain newlines
    subject = f"New message from {sender_name} via {config.store_name}"
    text_body = render_to_string("emails/contact_message.txt", context)
    html_body = render_to_string("emails/contact_message.html", context)
    message = EmailMultiAlternatives(
        subject,
        text_body,
        settings.DEFAULT_FROM_EMAIL,
        [recipient],
        reply_to=[contact.email],
    )
    message.attach_alternative(html_body, "text/html")
    try:
        message.send()
    except Exception:
        logger.exception("Could not email contact message %s.", contact.pk)
        return False
    return True
