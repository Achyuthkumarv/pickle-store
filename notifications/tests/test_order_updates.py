"""WhatsApp order updates follow the order: confirmed, shipped, cancelled, refunded. Email goes to
everyone as before; WhatsApp only to customers who asked at checkout, while the store has it
switched on and connected."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from core.models import SiteConfig
from notifications import services
from notifications.models import WhatsAppMessage
from orders import workflow
from orders.services import (
    REFUND_REQUESTED,
    expire_unpaid_order,
    mark_paid,
    record_refund,
    transition,
)
from orders.tests.factories import order_for

pytestmark = pytest.mark.django_db

Status = WhatsAppMessage.Status


@pytest.fixture
def run_after_commit(django_capture_on_commit_callbacks):
    """Run what the order change queues after its commit (emails and WhatsApp sends)."""

    def run(action, *args, **kwargs):
        with django_capture_on_commit_callbacks(execute=True):
            return action(*args, **kwargs)

    return run


def opted_in(variant, quantity=2, payment_method="cod", **fields):
    return order_for(
        [(variant, quantity)], payment_method=payment_method, whatsapp_updates=True, **fields
    )


def subjects(mailbox):
    return [message.subject for message in mailbox]


def test_a_cash_on_delivery_order_is_confirmed_on_whatsapp_and_by_email(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(opted_in, small)  # 2 × ₹199 + ₹60 delivery + ₹40 COD charge

    assert order.whatsapp_updates and order.whatsapp_opted_in_at is not None
    assert cloud_api.templates == ["order_confirmed"]
    assert cloud_api.calls[0]["json"]["to"] == "919876543210"
    assert cloud_api.parameters() == {
        "customer_name": "Asha",
        "order_number": order.number,
        "order_link": f"https://pickles.example{order.get_absolute_url()}",
        "order_total": "₹498",
        "payment": "Cash on Delivery: please keep ₹498 ready",
    }
    message = order.whatsapp_messages.get()
    assert (message.status, message.wamid, message.attempts) == (Status.SENT, "wamid.TEST0001", 1)
    assert subjects(mailoutbox) == [
        f"Order {order.number} confirmed | Amma's Pickles",
        f"New order {order.number}: ₹498 (Cash on Delivery)",
    ]


def test_customers_who_did_not_ask_get_email_only(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(order_for, [(small, 1)])

    assert not order.whatsapp_updates and order.whatsapp_messages.count() == 0
    assert cloud_api.calls == [] and len(mailoutbox) == 2


def test_nothing_goes_on_whatsapp_while_it_is_switched_off_or_not_connected(
    config, connected, settings, small, cloud_api, run_after_commit
):
    run_after_commit(opted_in, small)  # connected but switched off
    SiteConfig.objects.update(whatsapp_updates_enabled=True)
    settings.WHATSAPP_ACCESS_TOKEN = ""  # switched on but not connected
    run_after_commit(opted_in, small)

    assert WhatsAppMessage.objects.count() == 0 and cloud_api.calls == []


def test_an_online_order_is_confirmed_on_whatsapp_once_it_is_paid(
    whatsapp_on, small, cloud_api, run_after_commit
):
    order = run_after_commit(opted_in, small, payment_method="razorpay")
    assert cloud_api.calls == []  # waiting for the payment: nothing to tell yet

    run_after_commit(mark_paid, order, "pay_1", "checkout")
    run_after_commit(mark_paid, order, "pay_1", "webhook")  # the webhook confirms it again

    assert cloud_api.templates == ["order_confirmed"]
    assert cloud_api.parameters()["payment"] == "Paid online"


def test_shipping_sends_the_courier_and_tracking_number(
    whatsapp_on, small, cloud_api, run_after_commit
):
    order = run_after_commit(opted_in, small)
    order.tracking_courier, order.tracking_number = "DTDC", "D1234567890"
    order.save(update_fields=["tracking_courier", "tracking_number"])

    run_after_commit(workflow.ship, order, None)

    assert cloud_api.templates == ["order_confirmed", "order_shipped"]
    parameters = cloud_api.parameters()
    assert (parameters["courier"], parameters["tracking_number"]) == ("DTDC", "D1234567890")


def test_cancelling_a_cash_on_delivery_order_tells_the_customer(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(opted_in, small)

    run_after_commit(workflow.cancel, order, None, "Out of mango this season")

    assert cloud_api.templates == ["order_confirmed", "order_cancelled"]
    assert cloud_api.parameters()["refund_note"] == "No payment was taken."
    cancelled = mailoutbox[-1]
    assert cancelled.subject == f"Order {order.number} cancelled | Amma's Pickles"
    assert "No payment was taken." in cancelled.body
    assert "No payment was taken." in cancelled.alternatives[0][0]


def test_a_full_refund_that_cancels_sends_one_message_that_mentions_the_refund(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(opted_in, small, payment_method="razorpay")
    run_after_commit(mark_paid, order, "pay_1", "checkout")

    run_after_commit(record_refund, order, "rfnd_1", Decimal("458.00"), source=REFUND_REQUESTED)

    assert cloud_api.templates == ["order_confirmed", "order_cancelled"]
    assert cloud_api.parameters()["refund_note"].startswith("Your refund of ₹458 is on its way")
    assert mailoutbox[-1].subject == f"Order {order.number} cancelled | Amma's Pickles"
    assert not any(subject.startswith("Refund for") for subject in subjects(mailoutbox))


def test_each_partial_refund_gets_its_own_message(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(opted_in, small, payment_method="razorpay")
    run_after_commit(mark_paid, order, "pay_1", "checkout")

    run_after_commit(record_refund, order, "rfnd_1", Decimal("100.00"), source=REFUND_REQUESTED)
    run_after_commit(record_refund, order, "rfnd_1", Decimal("100.00"), source=REFUND_REQUESTED)
    run_after_commit(record_refund, order, "rfnd_2", Decimal("50.50"), source=REFUND_REQUESTED)

    assert cloud_api.templates == ["order_confirmed", "order_refunded", "order_refunded"]
    assert [
        call["json"]["template"]["components"][0]["parameters"][-1]["text"]
        for call in cloud_api.calls[1:]
    ] == ["₹100", "₹50.50"]
    refunds = [message for message in mailoutbox if message.subject.startswith("Refund for")]
    assert len(refunds) == 2 and "We have refunded ₹100" in refunds[0].body


def test_a_shipped_order_refunded_in_full_keeps_its_status_and_says_refunded(
    whatsapp_on, small, cloud_api, run_after_commit
):
    order = run_after_commit(opted_in, small, payment_method="razorpay")
    run_after_commit(mark_paid, order, "pay_1", "checkout")
    run_after_commit(transition, order, "shipped")

    run_after_commit(record_refund, order, "rfnd_1", Decimal("458.00"), source=REFUND_REQUESTED)

    order.refresh_from_db()
    assert order.status == "shipped"
    assert cloud_api.templates == ["order_confirmed", "order_shipped", "order_refunded"]


def test_an_unpaid_online_order_that_expires_tells_nobody(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    order = run_after_commit(opted_in, small, payment_method="razorpay")

    run_after_commit(expire_unpaid_order, order)

    assert cloud_api.calls == [] and mailoutbox == []


def test_a_rolled_back_change_sends_nothing(whatsapp_on, small, cloud_api, run_after_commit):
    order = run_after_commit(opted_in, small)
    cloud_api.calls.clear()

    def ship_then_fail():
        with transaction.atomic():
            order.tracking_courier, order.tracking_number = "DTDC", "D1"
            order.save(update_fields=["tracking_courier", "tracking_number"])
            transition(order, "shipped")
            raise RuntimeError("something else failed")

    with pytest.raises(RuntimeError):
        run_after_commit(ship_then_fail)

    assert cloud_api.calls == []
    assert not order.whatsapp_messages.filter(kind="shipped").exists()


def test_a_whatsapp_problem_never_stops_the_order(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(WhatsAppMessage.objects, "get_or_create", broken)

    order = run_after_commit(opted_in, small)

    assert order.status == "confirmed" and len(mailoutbox) == 2 and cloud_api.calls == []


def test_a_permanent_error_marks_the_message_failed(
    whatsapp_on, small, cloud_api, mailoutbox, run_after_commit
):
    cloud_api.fail(132001, "Template name does not exist in the translation")

    order = run_after_commit(opted_in, small)

    message = order.whatsapp_messages.get()
    assert message.status == Status.FAILED and message.error_code == 132001
    assert message.error == "Template name does not exist in the translation"
    assert order.status == "confirmed" and len(mailoutbox) == 2  # the email still went


def test_temporary_errors_are_retried_with_growing_waits_then_given_up(
    whatsapp_on, small, cloud_api, run_after_commit
):
    for _ in range(5):
        cloud_api.fail(130429, "Rate limit hit")
    order = run_after_commit(opted_in, small)
    message = order.whatsapp_messages.get()
    assert (message.status, message.attempts) == (Status.QUEUED, 1)

    assert services.send_due(now=message.last_attempt_at + timedelta(seconds=30)) == 0
    for attempt in range(2, 6):
        message.refresh_from_db()
        due_at = message.last_attempt_at + services.retry_delay(message.attempts)
        assert services.send_due(now=due_at) == 1
        message.refresh_from_db()
        assert message.attempts == attempt

    assert message.status == Status.FAILED and len(cloud_api.calls) == 5


def test_a_retried_message_is_sent_by_the_command(whatsapp_on, small, cloud_api, run_after_commit):
    cloud_api.reply(503, {})  # the first try fails; the next one works
    order = run_after_commit(opted_in, small)
    WhatsAppMessage.objects.filter(order=order).update(
        last_attempt_at=timezone.now() - timedelta(minutes=5)
    )

    call_command("send_whatsapp_updates")

    message = order.whatsapp_messages.get()
    assert message.status == Status.SENT and message.attempts == 2


def test_a_failed_message_can_be_sent_again_after_fixing_the_template(
    whatsapp_on, small, cloud_api, run_after_commit
):
    cloud_api.fail(132001, "Template name does not exist in the translation")
    order = run_after_commit(opted_in, small)
    message = order.whatsapp_messages.get()

    retried = services.retry_failed(message)

    assert retried.status == Status.SENT and retried.error == "" and retried.attempts == 1
