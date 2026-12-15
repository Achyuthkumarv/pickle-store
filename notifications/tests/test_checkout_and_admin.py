"""The WhatsApp choice at checkout, what the customer sees afterwards, and WhatsApp in the admin."""

import pytest

from cart.tests.factories import add
from notifications.models import WhatsAppMessage, WhatsAppReply
from orders.models import Order
from orders.tests.test_checkout import CHECKOUT, post_checkout

pytestmark = pytest.mark.django_db

BOX = 'name="whatsapp_updates"'


# ---------- Checkout ----------


def test_the_box_is_offered_only_while_whatsapp_is_on_and_never_ticked_in_advance(
    client, config, connected, small, settings
):
    add(client, small)
    assert BOX not in client.get(CHECKOUT).content.decode()  # connected, switched off

    config.whatsapp_updates_enabled = True
    config.save()
    page = client.get(CHECKOUT).content.decode()
    assert BOX in page and "Send me order updates on WhatsApp" in page
    box = page[page.index(BOX) - 200 : page.index(BOX) + 200]
    assert "checked" not in box

    settings.WHATSAPP_ACCESS_TOKEN = ""  # switched on, not connected
    assert BOX not in client.get(CHECKOUT).content.decode()


@pytest.mark.parametrize(("ticked", "wanted"), [("on", True), (None, False)])
def test_checkout_records_the_choice_and_when_it_was_made(
    client, whatsapp_on, small, cloud_api, ticked, wanted
):
    add(client, small)

    response = post_checkout(client, whatsapp_updates=ticked)

    assert response.status_code == 302
    order = Order.objects.get()
    assert order.whatsapp_updates is wanted
    assert (order.whatsapp_opted_in_at is not None) is wanted


def test_a_repeated_online_checkout_keeps_the_latest_choice(client, whatsapp_on, small):
    add(client, small)
    post_checkout(client, payment_method="razorpay")
    post_checkout(client, payment_method="razorpay", whatsapp_updates="on")

    order = Order.objects.get()  # the same unpaid order, reused
    assert order.whatsapp_updates and order.whatsapp_opted_in_at is not None


def test_the_order_page_says_where_updates_go(client, whatsapp_on, small, cloud_api):
    add(client, small)
    post_checkout(client, whatsapp_updates="on")
    order = Order.objects.get()

    content = client.get(order.get_absolute_url()).content.decode()

    assert "We'll also send updates on WhatsApp to +91 98765 43210." in content


# ---------- Admin ----------


@pytest.fixture
def order_with_updates(whatsapp_on, small, cloud_api, django_capture_on_commit_callbacks):
    from orders.tests.factories import order_for

    cloud_api.fail(131026, "Message undeliverable")
    with django_capture_on_commit_callbacks(execute=True):
        order = order_for([(small, 1)], whatsapp_updates=True)
    return order


def test_the_order_page_shows_the_choice_and_the_whatsapp_log(admin_client, order_with_updates):
    content = admin_client.get(
        f"/manage/orders/order/{order_with_updates.pk}/change/"
    ).content.decode()

    assert "Yes, asked for at checkout on" in content
    assert "WhatsApp updates" in content and "Order confirmed" in content
    assert "Message undeliverable" in content


def test_failed_updates_can_be_sent_again_from_the_list(
    admin_client, order_with_updates, cloud_api
):
    message = order_with_updates.whatsapp_messages.get()
    listed = admin_client.get("/manage/notifications/whatsappmessage/?status__exact=failed")
    assert list(listed.context["cl"].result_list) == [message]

    response = admin_client.post(
        "/manage/notifications/whatsappmessage/",
        {"action": "send_again", "_selected_action": [message.pk]},
        follow=True,
    )

    message.refresh_from_db()
    assert message.status == WhatsAppMessage.Status.SENT
    assert "1 of 1 failed update(s) sent this time." in [
        str(m) for m in response.context["messages"]
    ]


def test_the_log_can_not_be_edited_or_deleted(admin_client, order_with_updates):
    message = order_with_updates.whatsapp_messages.get()
    base = "/manage/notifications/whatsappmessage/"

    assert admin_client.get(f"{base}add/").status_code == 403
    assert admin_client.post(f"{base}{message.pk}/delete/").status_code == 403
    assert admin_client.post(f"{base}{message.pk}/change/", {"status": "read"}).status_code == 403


def test_opening_a_customers_message_marks_it_read(admin_client, order_with_updates):
    from django.utils import timezone

    reply = WhatsAppReply.objects.create(
        wamid="wamid.IN1",
        from_number="919876543210",
        name="Asha Rao",
        message_type="text",
        text="Thank you!",
        order=order_with_updates,
        sent_at=timezone.now(),
    )

    page = admin_client.get(f"/manage/notifications/whatsappreply/{reply.pk}/change/")

    reply.refresh_from_db()
    assert reply.is_read
    assert 'href="https://wa.me/919876543210"' in page.content.decode()


def test_the_dashboard_shows_whatsapp_tiles_only_while_it_is_on(
    admin_client, order_with_updates, config
):
    def labels():
        response = admin_client.get("/manage/")
        return {tile.label: tile for group in response.context["groups"] for tile in group.tiles}

    tiles = labels()
    assert tiles["WhatsApp updates failed"].value == "1"
    assert tiles["WhatsApp messages"].value == "0"

    config.whatsapp_updates_enabled = False
    config.save()
    assert "WhatsApp updates failed" not in labels()


def test_store_staff_can_read_customers_messages_but_not_resend_updates(
    staff_client, order_with_updates
):
    assert staff_client.get("/manage/notifications/whatsappreply/").status_code == 200
    assert staff_client.get("/manage/notifications/whatsappmessage/").status_code == 200
    listing = staff_client.get("/manage/notifications/whatsappmessage/")
    # Resending needs "change" on updates, which staff don't have: no actions at all.
    assert listing.context["action_form"] is None
    assert "send_again" not in listing.content.decode()


def test_the_settings_page_says_whether_whatsapp_is_connected(admin_client, config, settings):
    settings.WHATSAPP_ACCESS_TOKEN = ""
    page = admin_client.get(f"/manage/core/siteconfig/{config.pk}/change/").content.decode()
    assert "Not connected yet" in page

    settings.WHATSAPP_ACCESS_TOKEN = "token"
    settings.WHATSAPP_PHONE_NUMBER_ID = "123"
    page = admin_client.get(f"/manage/core/siteconfig/{config.pk}/change/").content.decode()
    assert "Connected: the server has the WhatsApp Business details." in page
