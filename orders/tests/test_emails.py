import logging

import pytest

from orders.emails import send_new_order_alert, send_order_confirmation, send_order_shipped
from orders.models import OrderStatus
from orders.services import mark_paid, transition

from .factories import order_for

pytestmark = pytest.mark.django_db


def html_of(message):
    ((body, mimetype),) = message.alternatives
    assert mimetype == "text/html"
    return body


def test_confirmation_email_for_a_cod_order(config, small, large, mailoutbox):
    order = order_for([(small, 2), (large, 1)])

    assert send_order_confirmation(order.pk) is True

    (message,) = mailoutbox
    assert message.to == ["asha@example.com"]
    assert message.reply_to == ["support@example.com"]
    assert message.subject == f"Order {order.number} confirmed | Amma's Pickles"
    order_url = f"https://pickles.example{order.get_absolute_url()}"
    # Plain text: absolute order link, items, totals, address and the cash to keep ready.
    assert f"View your order: {order_url}" in message.body
    assert "- Mango Pickle (250 g) x 2: ₹398" in message.body
    assert "Cash on delivery charge: ₹40" in message.body
    assert "Total: ₹1,137 (inclusive of all taxes)" in message.body
    assert "Please keep ₹1,137 ready" in message.body
    assert "Hyderabad, Telangana 500034" in message.body
    assert "&amp;" not in message.body and "&#x27;" not in message.body  # not HTML-escaped
    # HTML: table layout with inline styles, the same absolute link.
    html = html_of(message)
    assert f'href="{order_url}"' in html
    assert '<table role="presentation"' in html and 'style="' in html
    assert "Amma&#x27;s Pickles" in html and "Thank you, Asha!" in html
    assert "<strong>₹1,137</strong>" in html


def test_confirmation_email_for_a_paid_online_order(config, small, mailoutbox):
    order = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(order, "pay_1", "checkout")

    send_order_confirmation(order.pk)

    assert "We've received your payment of ₹259" in mailoutbox[0].body
    assert "Payment: Paid online" in mailoutbox[0].body


def test_whatsapp_and_phone_help_in_customer_emails(config, small, mailoutbox):
    config.whatsapp_number = "98480 22338"
    config.phone = "040 2345 6789"
    config.save()
    order = order_for([(small, 1)])

    send_order_confirmation(order.pk)

    assert "- WhatsApp: https://wa.me/919848022338?text=" in mailoutbox[0].body
    assert "- Call us on 040 2345 6789" in mailoutbox[0].body


def test_owner_alert_is_plain_text_with_everything_to_pack_the_order(config, small, mailoutbox):
    order = order_for([(small, 2)], customer_note="Leave with the watchman")

    assert send_new_order_alert(order.pk) is True

    (message,) = mailoutbox
    assert message.to == ["owner@example.com"] and message.reply_to == ["asha@example.com"]
    assert message.subject == f"New order {order.number}: ₹498 (Cash on Delivery)"
    assert message.alternatives == []
    assert "Collect ₹498 in cash on delivery." in message.body
    assert "- Mango Pickle (250 g) x 2: ₹398" in message.body
    assert "+91 98765 43210" in message.body
    assert "Delivery instructions: Leave with the watchman" in message.body
    assert (
        f"Open the order in admin: https://pickles.example/manage/orders/order/{order.pk}/change/"
        in message.body
    )


def test_owner_alert_falls_back_to_the_support_address(config, small, mailoutbox):
    config.order_alert_email = ""
    config.save()

    send_new_order_alert(order_for([(small, 1)]).pk)

    assert mailoutbox[0].to == ["support@example.com"]


def test_no_alert_address_means_a_warning_and_no_email(config, small, mailoutbox, caplog):
    config.order_alert_email = config.support_email = ""
    config.save()
    order = order_for([(small, 1)])

    with caplog.at_level(logging.WARNING, logger="orders.emails"):
        assert send_new_order_alert(order.pk) is False

    assert mailoutbox == []
    assert f"Order {order.number} placed; no order alert or support email" in caplog.text


def test_customer_email_without_a_support_address_has_no_reply_to(config, small, mailoutbox):
    config.support_email = ""
    config.save()

    send_order_confirmation(order_for([(small, 1)]).pk)

    assert mailoutbox[0].reply_to == []
    assert "Send us a message: https://pickles.example/contact/" in mailoutbox[0].body


def test_shipped_email_has_the_tracking_details(config, small, mailoutbox):
    order = order_for([(small, 1)])
    order.tracking_courier, order.tracking_number = "DTDC", "D1234567"
    order.save(update_fields=["tracking_courier", "tracking_number"])
    transition(order, OrderStatus.SHIPPED)

    assert send_order_shipped(order.pk) is True

    (message,) = mailoutbox
    assert message.subject == f"Your order {order.number} is on its way | Amma's Pickles"
    assert "Courier: DTDC" in message.body and "Tracking number: D1234567" in message.body
    assert f"Track your order: https://pickles.example{order.get_absolute_url()}" in message.body
    html = html_of(message)
    assert "D1234567" in html and "DTDC" in html


def test_site_url_with_a_trailing_slash(config, small, mailoutbox, settings):
    settings.SITE_URL = "https://pickles.example/"
    order = order_for([(small, 1)])

    send_order_confirmation(order.pk)

    assert f"https://pickles.example{order.get_absolute_url()}" in mailoutbox[0].body


def test_mail_failures_are_logged_never_raised(config, small, settings, caplog):
    settings.EMAIL_BACKEND = "core.tests.failing_email_backend.FailingBackend"
    order = order_for([(small, 1)])

    assert send_order_confirmation(order.pk) is False
    assert send_new_order_alert(order.pk) is False
    assert send_order_shipped(order.pk) is False
    assert send_order_confirmation(987654) is False  # an order that is gone

    assert caplog.text.count("Could not send") == 4


def test_email_functions_take_ids():
    import inspect

    for function in (send_order_confirmation, send_new_order_alert, send_order_shipped):
        assert list(inspect.signature(function).parameters) == ["order_id"]


def test_owner_alert_describes_the_payment_for_the_owner(config, small, mailoutbox):
    cod = order_for([(small, 1)])
    online = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(online, "pay_1", "webhook")
    mailoutbox.clear()

    send_new_order_alert(cod.pk)
    send_new_order_alert(online.pk)

    assert "Payment: Cash on Delivery (to be paid on delivery)" in mailoutbox[0].body
    assert "Payment: Online payment (paid)" in mailoutbox[1].body
    assert "Collect" not in mailoutbox[1].body
