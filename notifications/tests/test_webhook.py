"""/notifications/whatsapp/webhook/: Meta's subscription check, delivery reports and customers'
messages. Only requests signed with the app secret are read."""

import hashlib
import hmac
import json

import pytest
from django.test import Client

from notifications.models import WhatsAppMessage, WhatsAppReply
from orders.tests.factories import order_for

from .conftest import APP_SECRET, NUMBER_ID, VERIFY_TOKEN

pytestmark = pytest.mark.django_db

URL = "/notifications/whatsapp/webhook/"
Status = WhatsAppMessage.Status


def signed_post(client, payload, secret=APP_SECRET, body=None):
    raw = body if body is not None else json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        URL, raw, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=signature
    )


def change(value, number_id=NUMBER_ID):
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "919000000000", "phone_number_id": number_id},
        **value,
    }
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "1", "changes": [{"value": value, "field": "messages"}]}],
    }


def report(wamid, status, **extra):
    return change(
        {
            "statuses": [
                {
                    "id": wamid,
                    "status": status,
                    "timestamp": "1790000000",
                    "recipient_id": "919876543210",
                    **extra,
                }
            ]
        }
    )


def incoming(wamid="wamid.IN1", text="When will my order arrive?", sender="919876543210"):
    return change(
        {
            "contacts": [{"profile": {"name": "Asha Rao"}, "wa_id": sender}],
            "messages": [
                {
                    "from": sender,
                    "id": wamid,
                    "timestamp": "1790000000",
                    "type": "text",
                    "text": {"body": text},
                }
            ],
        }
    )


@pytest.fixture
def sent(whatsapp_on, small, cloud_api, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        order = order_for([(small, 1)], whatsapp_updates=True)
    return order.whatsapp_messages.get()


# ---------- Subscribing ----------


def test_meta_subscribes_with_the_verify_token(client, connected):
    ok = client.get(
        URL,
        {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1158201444"},
    )
    wrong = client.get(
        URL, {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "x"}
    )
    no_mode = client.get(URL, {"hub.verify_token": VERIFY_TOKEN, "hub.challenge": "x"})

    assert (ok.status_code, ok.content, ok["Content-Type"]) == (200, b"1158201444", "text/plain")
    assert wrong.status_code == 403 and no_mode.status_code == 403


def test_no_subscription_without_a_verify_token_on_the_server(client, settings):
    settings.WHATSAPP_VERIFY_TOKEN = ""

    response = client.get(
        URL, {"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "x"}
    )

    assert response.status_code == 403


# ---------- Signatures ----------


def test_unsigned_or_wrongly_signed_posts_are_refused(client, sent):
    payload = report(sent.wamid, "delivered")

    unsigned = client.post(URL, json.dumps(payload), content_type="application/json")
    forged = signed_post(client, payload, secret="not-the-app-secret")

    assert unsigned.status_code == 403 and forged.status_code == 403
    sent.refresh_from_db()
    assert sent.status == Status.SENT


def test_signed_posts_need_no_csrf_token(sent):
    strict = Client(enforce_csrf_checks=True)

    assert signed_post(strict, report(sent.wamid, "delivered")).status_code == 200


def test_signed_but_unreadable_bodies_are_refused(client, connected):
    assert signed_post(client, None, body=b"not json").status_code == 400
    assert signed_post(client, None, body=b"[1, 2]").status_code == 400


def test_only_get_and_post(client, connected):
    assert client.put(URL).status_code == 405


# ---------- Delivery reports ----------


def test_delivery_reports_only_move_forward(client, sent):
    for status in ("delivered", "read", "delivered", "sent"):
        assert signed_post(client, report(sent.wamid, status)).status_code == 200

    sent.refresh_from_db()
    assert sent.status == Status.READ and sent.status_changed_at is not None


def test_a_failed_delivery_keeps_metas_reason(client, sent):
    failure = report(
        sent.wamid,
        "failed",
        errors=[
            {
                "code": 131026,
                "title": "Message undeliverable",
                "error_data": {"details": "The number isn't on WhatsApp."},
            }
        ],
    )

    signed_post(client, failure)
    signed_post(client, report(sent.wamid, "delivered"))  # nothing after a failure

    sent.refresh_from_db()
    assert (sent.status, sent.error_code) == (Status.FAILED, 131026)
    assert sent.error == "Message undeliverable The number isn't on WhatsApp."


def test_reports_for_unknown_messages_or_other_numbers_are_ignored(client, sent):
    assert signed_post(client, report("wamid.UNKNOWN", "read")).status_code == 200
    other = report(sent.wamid, "read")
    other["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999"

    assert signed_post(client, other).status_code == 200
    sent.refresh_from_db()
    assert sent.status == Status.SENT


# ---------- Customers' messages ----------


def test_a_customers_message_is_kept_linked_to_their_order_and_emailed_to_the_store(
    client, sent, mailoutbox, django_capture_on_commit_callbacks
):
    mailoutbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        signed_post(client, incoming())
        signed_post(client, incoming())  # Meta delivers it again

    reply = WhatsAppReply.objects.get()
    assert (reply.name, reply.from_number, reply.text) == (
        "Asha Rao",
        "919876543210",
        "When will my order arrive?",
    )
    assert reply.order == sent.order and not reply.is_read
    [email] = mailoutbox
    assert email.to == ["support@example.com"]
    assert email.subject == f"WhatsApp from Asha Rao about order {sent.order.number}"
    assert "When will my order arrive?" in email.body
    assert "https://wa.me/919876543210" in email.body


def test_a_message_from_someone_without_an_order_is_still_kept(client, connected, config):
    signed_post(client, incoming(sender="919000011111", text="Do you ship to Pune?"))

    reply = WhatsAppReply.objects.get()
    assert reply.order is None and reply.text == "Do you ship to Pune?"


def test_other_kinds_of_messages_are_described(client, connected, config):
    photo = incoming()
    photo["entry"][0]["changes"][0]["value"]["messages"][0] = {
        "from": "919876543210",
        "id": "wamid.IMG",
        "timestamp": "1790000000",
        "type": "image",
        "image": {"caption": "The lid was broken", "id": "media1"},
    }
    sticker = incoming(wamid="wamid.STK")
    sticker["entry"][0]["changes"][0]["value"]["messages"][0].update(
        {"type": "sticker", "id": "wamid.STK"}
    )
    sticker["entry"][0]["changes"][0]["value"]["messages"][0].pop("text")

    signed_post(client, photo)
    signed_post(client, sticker)

    texts = dict(WhatsAppReply.objects.values_list("wamid", "text"))
    assert texts == {"wamid.IMG": "The lid was broken", "wamid.STK": "[sticker]"}
