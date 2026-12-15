"""Meta's WhatsApp webhook: /notifications/whatsapp/webhook/.

GET: Meta checks the endpoint when it is subscribed (hub.mode=subscribe, hub.verify_token equal
to settings.WHATSAPP_VERIFY_TOKEN): answer with hub.challenge.
POST: delivery reports and customers' messages, signed with X-Hub-Signature-256. The raw body is
checked before it is read as JSON; anything unsigned or wrongly signed is refused (403).
https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint/
Meta retries non-200 answers for up to 7 days, so processing is safe to repeat.
"""

import hmac
import json

from django.conf import settings
from django.http import (
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
)
from django.views.decorators.csrf import csrf_exempt

from . import services


@csrf_exempt  # Meta can't send a CSRF token; the signature check replaces it
def whatsapp_webhook(request):
    if request.method == "GET":
        token = settings.WHATSAPP_VERIFY_TOKEN
        given = request.GET.get("hub.verify_token", "")
        if (
            token
            and request.GET.get("hub.mode") == "subscribe"
            and hmac.compare_digest(given.encode(), token.encode())
        ):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden()
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    if not services.valid_signature(request.body, request.headers.get("X-Hub-Signature-256", "")):
        return HttpResponseForbidden()
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest()
    if not isinstance(payload, dict):
        return HttpResponseBadRequest()
    services.process_webhook(payload)
    return HttpResponse(status=200)
