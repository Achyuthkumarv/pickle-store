"""A signed checkout result that Razorpay doesn't vouch for is held: the order waits (not paid,
no stock, no email), is flagged, can't be paid again or reused, and the webhook still confirms a
genuine capture. Only an unreachable Razorpay falls back to the verified signature."""

import logging
from datetime import timedelta

import pytest
import requests
from django.core.management import call_command
from django.utils import timezone
from razorpay.errors import BadRequestError, GatewayError, ServerError

from cart.models import Cart
from orders.models import Order, OrderStatus, OrderStatusLog
from orders.services import create_order_from_cart
from orders.tests.factories import checkout_data

from .factories import VERIFY_URL, payment_entity, payment_event, post_webhook, verify_data

pytestmark = pytest.mark.django_db

HELD_TEXT = (
    "We're confirming your payment. You'll get an email as soon as it's confirmed — please "
    "don't pay again."
)
FAKE = "pay_NeverExisted01"


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


def hold(client, order, razorpay_api, payment_id=FAKE):
    razorpay_api.payment.fetch.side_effect = BadRequestError("The id provided does not exist")
    return client.post(VERIFY_URL, verify_data(order, payment_id=payment_id))


def test_a_4xx_from_razorpay_holds_the_payment(
    client, online_order, small, razorpay_api, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        response = hold(client, online_order, razorpay_api)

    assert response.status_code == 302
    assert response["Location"] == online_order.get_absolute_url()
    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("pending_payment", "pending")
    assert online_order.razorpay_payment_id == FAKE
    assert online_order.is_payment_held and not online_order.can_retry_payment
    assert online_order.needs_attention
    assert (
        f'Payment {FAKE} held, not marked paid: Razorpay answered "The id provided does not '
        'exist" when asked about it.'
    ) in online_order.admin_note
    assert stock(small) == 10 and not online_order.stock_deducted and mailoutbox == []
    assert not OrderStatusLog.objects.filter(order=online_order, to_status="confirmed").exists()


def test_a_held_order_page_says_so_and_offers_no_pay_button(client, online_order, razorpay_api):
    hold(client, online_order, razorpay_api)

    content = client.get(online_order.get_absolute_url()).content.decode()

    assert "<h1>Confirming your payment</h1>" in content
    assert HELD_TEXT in content
    assert online_order.get_pay_url() not in content and "Complete payment" not in content
    assert 'href="/contact/"' in content  # no WhatsApp number set: the contact page
    assert "Online payment · being confirmed" in content


def test_a_held_order_page_links_to_whatsapp_when_there_is_a_number(
    client, config, online_order, razorpay_api
):
    config.whatsapp_number = "+91 98480 22338"
    config.save()
    hold(client, online_order, razorpay_api)

    content = client.get(online_order.get_absolute_url()).content.decode()

    assert "Chat with us on WhatsApp</a> and mention" in content


def test_the_pay_page_of_a_held_order_shows_no_checkout(client, online_order, razorpay_api):
    hold(client, online_order, razorpay_api)

    response = client.get(online_order.get_pay_url())

    assert response.status_code == 200
    content = response.content.decode()
    assert "<h1>Confirming your payment</h1>" in content and HELD_TEXT in content
    assert "rzp-options" not in content and "checkout.razorpay.com" not in content
    assert "data-pay-button" not in content and "data-verify-form" not in content


def test_a_held_order_is_neither_reused_by_checkout_nor_expired(
    client, config, online_order, razorpay_api
):
    hold(client, online_order, razorpay_api)
    cart = Cart.objects.get(pk=online_order.source_cart_id)

    again = create_order_from_cart(
        cart, checkout_data(payment_method="razorpay"), None, config=config
    )
    Order.objects.filter(pk=online_order.pk).update(created_at=timezone.now() - timedelta(hours=72))
    call_command("expire_pending_orders")

    assert again.pk != online_order.pk
    online_order.refresh_from_db()
    assert online_order.status == OrderStatus.PENDING_PAYMENT and online_order.is_payment_held


@pytest.mark.parametrize("status", ["created", "refunded"])
def test_a_payment_razorpay_has_in_another_state_is_held(
    client, online_order, small, razorpay_api, status
):
    razorpay_api.payment.fetch.return_value = payment_entity(online_order, status=status)

    response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == online_order.get_absolute_url()
    online_order.refresh_from_db()
    assert online_order.is_payment_held and online_order.payment_status == "pending"
    assert f"Razorpay has it as '{status}', not captured." in online_order.admin_note
    assert stock(small) == 10


def test_an_unreadable_success_reply_is_held(client, online_order, razorpay_api):
    razorpay_api.payment.fetch.return_value = "{}"

    client.post(VERIFY_URL, verify_data(online_order))

    online_order.refresh_from_db()
    assert online_order.is_payment_held and online_order.payment_status == "pending"


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectionError("no route"),
        requests.exceptions.ConnectTimeout("connect timed out"),
        requests.exceptions.ReadTimeout("read timed out"),
        ServerError("The server encountered an error. The incident has been reported to admins"),
        GatewayError("Payment processing failed due to error at bank or wallet gateway"),
    ],
)
def test_only_an_unreachable_razorpay_falls_back_to_the_signature(
    client, online_order, small, razorpay_api, caplog, error
):
    razorpay_api.payment.fetch.side_effect = error

    with caplog.at_level(logging.WARNING):
        response = client.post(VERIFY_URL, verify_data(online_order))

    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid" and stock(small) == 8
    assert "marking it paid on its verified signature" in caplog.text


def test_a_held_payment_is_confirmed_once_by_the_webhook(
    client, online_order, small, razorpay_api, mailoutbox, django_capture_on_commit_callbacks
):
    """Razorpay briefly didn't know a genuine payment; its capture webhook confirms it."""
    genuine = "pay_Genuine00000001"
    hold(client, online_order, razorpay_api, payment_id=genuine)
    captured = payment_entity(online_order, payment_id=genuine)

    with django_capture_on_commit_callbacks(execute=True):
        post_webhook(client, payment_event("payment.captured", captured), event_id="evt_H1")
        post_webhook(client, payment_event("order.paid", captured), event_id="evt_H2")

    online_order.refresh_from_db()
    assert (online_order.status, online_order.payment_status) == ("confirmed", "paid")
    assert online_order.razorpay_payment_id == genuine and not online_order.is_payment_held
    assert stock(small) == 8 and len(mailoutbox) == 2
    assert OrderStatusLog.objects.filter(order=online_order, to_status="confirmed").count() == 1


def test_a_held_fake_payment_gives_way_to_the_genuine_one(client, online_order, razorpay_api):
    hold(client, online_order, razorpay_api)
    genuine = payment_entity(online_order, payment_id="pay_Genuine00000001")

    post_webhook(client, payment_event("payment.captured", genuine))

    online_order.refresh_from_db()
    assert online_order.payment_status == "paid"
    assert online_order.razorpay_payment_id == "pay_Genuine00000001"


def test_a_held_order_is_confirmed_on_a_later_visit_when_razorpay_has_captured_it(
    client, online_order, razorpay_api
):
    hold(client, online_order, razorpay_api)
    captured = payment_entity(online_order, payment_id="pay_Genuine00000001")
    razorpay_api.order.payments.return_value = {"count": 1, "items": [captured]}

    response = client.get(online_order.get_pay_url())

    assert response["Location"] == f"{online_order.get_absolute_url()}?placed=1"
    online_order.refresh_from_db()
    assert online_order.payment_status == "paid"


def test_a_hold_is_never_recorded_on_the_order_another_payment_belongs_to(
    client, config, small, online_order, razorpay_api
):
    """The payment id is another order's: it stays there, and this order stays payable."""
    from orders.services import mark_paid
    from orders.tests.factories import order_for

    other = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(other, FAKE, "webhook")

    response = hold(client, online_order, razorpay_api)

    assert response["Location"] == online_order.get_pay_url()
    online_order.refresh_from_db()
    assert online_order.razorpay_payment_id == "" and online_order.can_retry_payment
    assert online_order.needs_attention
