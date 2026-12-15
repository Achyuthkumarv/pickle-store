"""A small client for Meta's WhatsApp Cloud API: send one approved template message.

POST https://graph.facebook.com/<version>/<phone number id>/messages with a Bearer token and
  {"messaging_product": "whatsapp", "recipient_type": "individual", "to": "919876543210",
   "type": "template", "template": {"name": ..., "language": {"code": ...},
   "components": [{"type": "body", "parameters": [
       {"type": "text", "parameter_name": "customer_name", "text": "Asha"}, ...]}]}}
The reply's messages[0].id (a "wamid") identifies the message in later delivery reports.
Message API: https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/message-api
Named parameters: https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/components/
Errors: https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes
"""

import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

API_ROOT = "https://graph.facebook.com"
# (connect, read) seconds: a slow API must not hold up a checkout or a payment webhook.
TIMEOUT = (3.05, 10)
# Meta's temporary problems, worth trying again later (error-codes page): rate limit, unknown
# error, too many messages to one person, temporarily unavailable, expired token (fixed by a new
# one). Everything else (bad parameter, missing or unapproved template, not on WhatsApp) is final.
RETRYABLE_CODES = {1, 2, 4, 190, 130429, 131000, 131056}


class WhatsAppError(Exception):
    """A send that failed. str() is Meta's message; retryable says whether to try again later."""

    def __init__(self, message, *, code=None, retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def is_configured():
    """True when the server has the token and the sending number's id."""
    return bool(settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID)


def one_line(text):
    """Parameter text on one line with single spaces: WhatsApp refuses parameter values with line
    breaks, tabs or long runs of spaces."""
    return " ".join(str(text).split())


def template_payload(to, template, language, parameters):
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "template",
        "template": {
            "name": template,
            "language": {"code": language},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "parameter_name": name, "text": one_line(value)}
                        for name, value in parameters.items()
                    ],
                }
            ],
        },
    }


def send_template(to, template, language, parameters):
    """Send one template message; returns its WhatsApp message id. Raises WhatsAppError."""
    if not is_configured():
        raise WhatsAppError("WhatsApp is not set up on the server.", retryable=False)
    url = f"{API_ROOT}/{settings.WHATSAPP_API_VERSION}/{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}
    try:
        response = requests.post(
            url,
            json=template_payload(to, template, language, parameters),
            headers=headers,
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise WhatsAppError(
            f"Could not reach WhatsApp: {error.__class__.__name__}.", retryable=True
        ) from error
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code >= 400 or "error" in data:
        error = data.get("error") or {}
        code = error.get("code")
        details = (error.get("error_data") or {}).get("details") or ""
        message = one_line(" ".join(filter(None, [error.get("message"), details])))
        message = message or f"WhatsApp answered HTTP {response.status_code}."
        retryable = code in RETRYABLE_CODES or (code is None and response.status_code >= 500)
        raise WhatsAppError(message, code=code, retryable=retryable)
    try:
        return data["messages"][0]["id"]
    except (KeyError, IndexError, TypeError) as error:
        raise WhatsAppError("WhatsApp's reply had no message id.", retryable=True) from error
