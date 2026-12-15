"""The order list in the admin: columns, search, filters and the bulk actions."""

import csv
import io
from datetime import timedelta
from decimal import Decimal

import pytest
import requests
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from orders.admin import OrderAdmin
from orders.models import Order
from orders.services import mark_paid, transition
from payments.client import to_paise
from payments.services import ensure_razorpay_order

from .admin_helpers import (
    CHANGELIST,
    PAYMENT,
    change_url,
    messages_in,
    paid_online_order,
    refund_reply,
    run_action,
    stock,
)
from .factories import order_for

pytestmark = pytest.mark.django_db


def listed(client, **params):
    return [order.pk for order in client.get(CHANGELIST, params).context["cl"].result_list]


# ---------- Pages ----------


def test_order_list_and_change_pages(admin_client, config, small):
    order = order_for([(small, 2)])

    changelist = admin_client.get(CHANGELIST)
    change = admin_client.get(change_url(order))

    assert changelist.status_code == 200 and order.number in changelist.content.decode()
    assert change.status_code == 200
    content = change.content.decode()
    assert "Mango Pickle" in content and "Order placed (Cash on Delivery)" in content
    form = change.context["adminform"].form
    assert "status" not in form.fields and "total" not in form.fields
    assert "payment_status" not in form.fields
    assert {"tracking_courier", "tracking_number", "new_note"} <= set(form.fields)
    # The ledger and the flag aren't editable: notes are only added, the flag has its buttons.
    assert "admin_note" not in form.fields and "needs_attention" not in form.fields


def test_orders_can_not_be_added_or_deleted_in_the_admin(admin_client, config, small):
    order = order_for([(small, 1)])

    assert admin_client.get(f"{CHANGELIST}add/").status_code == 403
    assert admin_client.post(f"{CHANGELIST}{order.pk}/delete/").status_code == 403
    assert Order.objects.filter(pk=order.pk).exists()
    actions = [
        name
        for name, _ in admin_client.get(CHANGELIST).context["action_form"].fields["action"].choices
    ]
    assert "delete_selected" not in actions
    response = run_action(admin_client, "delete_selected", order)
    assert Order.objects.filter(pk=order.pk).exists()
    assert "No action selected." in messages_in(response)


def test_saving_the_form_never_undoes_a_payment_that_arrived_meanwhile(
    admin_client, config, small, monkeypatch
):
    order = order_for([(small, 1)], payment_method="razorpay")
    form = admin_client.get(change_url(order)).context["adminform"].form
    data = {name: form[name].value() or "" for name in form.fields}
    data.update(
        {
            "tracking_courier": "DTDC",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "1",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-id": str(order.items.get().pk),
            "items-0-order": str(order.pk),
            "status_logs-TOTAL_FORMS": "1",
            "status_logs-INITIAL_FORMS": "1",
            "status_logs-MIN_NUM_FORMS": "0",
            "status_logs-MAX_NUM_FORMS": "1000",
            "status_logs-0-id": str(order.status_logs.get().pk),
            "status_logs-0-order": str(order.pk),
            "whatsapp_messages-TOTAL_FORMS": "0",
            "whatsapp_messages-INITIAL_FORMS": "0",
            "whatsapp_messages-MIN_NUM_FORMS": "0",
            "whatsapp_messages-MAX_NUM_FORMS": "1000",
        }
    )
    # The payment webhook lands after the admin has loaded the order and before it saves it.
    load = OrderAdmin.get_object

    def load_then_payment_arrives(self, request, object_id, from_field=None):
        loaded = load(self, request, object_id, from_field)
        if request.method == "POST":
            mark_paid(Order.objects.get(pk=object_id), "pay_1", "webhook")
        return loaded

    monkeypatch.setattr(OrderAdmin, "get_object", load_then_payment_arrives)

    response = admin_client.post(change_url(order), data)

    assert response.status_code == 302, response.context["adminform"].form.errors
    order.refresh_from_db()
    assert order.tracking_courier == "DTDC"
    assert (order.status, order.payment_status) == ("confirmed", "paid")


def test_the_list_shows_status_payment_and_attention_at_a_glance(admin_client, config, small):
    order = order_for([(small, 2)])  # 2 × ₹199 + ₹60 delivery + ₹40 COD charge
    Order.objects.filter(pk=order.pk).update(needs_attention=True)

    content = admin_client.get(CHANGELIST).content.decode()

    assert '<span class="store-badge store-badge--new">Confirmed</span>' in content
    assert '<span class="store-badge store-badge--new">COD: to collect</span>' in content
    assert '<a href="tel:+919876543210">+91 98765 43210</a>' in content
    assert "₹498" in content
    assert f'{order.number} <span class="store-flag" title=' in content
    assert '<span class="visually-hidden"> needs attention</span>' in content


def test_the_list_needs_the_same_queries_however_many_orders_it_shows(admin_client, config, small):
    order_for([(small, 1)])
    with CaptureQueriesContext(connection) as one:
        admin_client.get(CHANGELIST)
    for _ in range(4):
        order_for([(small, 1)])

    with CaptureQueriesContext(connection) as five:
        response = admin_client.get(CHANGELIST)

    assert response.context["cl"].result_count == 5
    assert len(five) == len(one)


@pytest.mark.parametrize(
    "term", ["9876543210", "+91 98765 43210", "+919876543210", "098765-43210", "43210"]
)
def test_search_finds_a_mobile_number_however_it_is_typed(admin_client, config, small, term):
    wanted = order_for([(small, 1)])
    order_for([(small, 1)], phone="9123456789")

    assert listed(admin_client, q=term) == [wanted.pk]


def test_search_by_order_number_email_or_razorpay_id_and_filters_still_apply(
    admin_client, config, small
):
    cod = order_for([(small, 1)])
    online = paid_online_order(small, 1)

    assert listed(admin_client, q=cod.number) == [cod.pk]
    assert listed(admin_client, q=cod.number.removeprefix("PKL-")) == [cod.pk]
    assert listed(admin_client, q=PAYMENT) == [online.pk]
    assert set(listed(admin_client, q="asha@example.com")) == {cod.pk, online.pk}
    assert listed(admin_client, q="98765 43210", payment_method__exact="cod") == [cod.pk]


def test_the_to_do_filter_lists_the_work_queues(admin_client, config, small):
    confirmed = order_for([(small, 1)])
    processing = transition(order_for([(small, 1)]), "processing")
    shipped = transition(order_for([(small, 1)]), "shipped")
    old_unpaid = order_for([(small, 1)], payment_method="razorpay")
    Order.objects.filter(pk=old_unpaid.pk).update(created_at=timezone.now() - timedelta(minutes=61))
    order_for([(small, 1)], payment_method="razorpay")  # unpaid for a minute: not overdue

    assert set(listed(admin_client, todo="fulfil")) == {confirmed.pk, processing.pk}
    assert listed(admin_client, todo="unpaid") == [old_unpaid.pk]
    assert listed(admin_client, todo="cash") == [shipped.pk]
    filters = [spec.title for spec in admin_client.get(CHANGELIST).context["cl"].filter_specs]
    assert filters == [
        "to-do list",
        "status",
        "payment status",
        "payment method",
        "needs attention",
        "date placed",
    ]


# ---------- Bulk actions ----------


def test_mark_processing_moves_confirmed_orders_and_explains_the_rest(
    admin_client, admin_user, config, small
):
    confirmed = order_for([(small, 1)])
    shipped = transition(order_for([(small, 1)]), "shipped")

    response = run_action(admin_client, "mark_processing", confirmed, shipped)

    confirmed.refresh_from_db()
    shipped.refresh_from_db()
    assert (confirmed.status, shipped.status) == ("processing", "shipped")
    log = confirmed.status_logs.last()
    assert (log.to_status, log.changed_by, log.note) == (
        "processing",
        admin_user,
        "Packing started",
    )
    notes = messages_in(response)
    assert "1 order moved to processing." in notes
    assert (
        f"1 order skipped:<ul class='store-skipped'><li>Order {shipped.number} can&#x27;t go from "
        "Shipped to Processing.</li></ul>" in notes
    )


def test_mark_shipped_needs_a_tracking_number_then_emails_the_customer(
    admin_client, admin_user, config, small, mailoutbox, django_capture_on_commit_callbacks
):
    order = order_for([(small, 1)])

    with django_capture_on_commit_callbacks(execute=True):
        response = run_action(admin_client, "mark_shipped", order)

    order.refresh_from_db()
    assert (order.status, order.shipped_at) == ("confirmed", None)
    assert mailoutbox == []
    assert any(
        f"Order {order.number} can&#x27;t be marked as shipped yet: save the courier and the "
        "tracking number on the order page first." in note
        for note in messages_in(response)
    )

    # A tracking number alone isn't enough: the shipped email names the courier too.
    Order.objects.filter(pk=order.pk).update(tracking_number="D1234567890")
    with django_capture_on_commit_callbacks(execute=True):
        response = run_action(admin_client, "mark_shipped", order)
    order.refresh_from_db()
    assert order.status == "confirmed" and mailoutbox == []
    assert any(
        f"Order {order.number} can&#x27;t be marked as shipped yet: save the courier on the "
        "order page first." in note
        for note in messages_in(response)
    )

    Order.objects.filter(pk=order.pk).update(tracking_courier="DTDC")
    with django_capture_on_commit_callbacks(execute=True):
        response = run_action(admin_client, "mark_shipped", order)

    order.refresh_from_db()
    assert order.status == "shipped" and order.shipped_at is not None
    log = order.status_logs.last()
    assert (log.to_status, log.changed_by) == ("shipped", admin_user)
    assert log.note == "Shipped with DTDC, tracking number D1234567890"
    [email] = mailoutbox
    assert email.subject == f"Your order {order.number} is on its way | Amma's Pickles"
    assert "Courier: DTDC" in email.body and "Tracking number: D1234567890" in email.body
    assert (
        "1 order marked as shipped; the customers are being emailed the tracking number."
        in messages_in(response)
    )


def test_mark_delivered(admin_client, admin_user, config, small):
    order = transition(order_for([(small, 1)]), "shipped")

    run_action(admin_client, "mark_delivered", order)

    order.refresh_from_db()
    assert order.status == "delivered" and order.delivered_at is not None
    assert order.status_logs.last().changed_by == admin_user


def test_mark_cod_collected_is_for_cash_on_delivery_orders_only(admin_client, config, small):
    cod = transition(transition(order_for([(small, 1)]), "shipped"), "delivered")
    online = paid_online_order(small, 1)

    response = run_action(admin_client, "mark_cod_collected", cod, online)

    cod.refresh_from_db()
    online.refresh_from_db()
    assert cod.payment_status == "cod_collected" and cod.paid_at is not None
    assert "Cash collected (marked by admin@example.com)." in cod.admin_note
    assert online.payment_status == "paid"
    notes = messages_in(response)
    assert "Cash recorded as collected for 1 order." in notes
    assert any(f"Order {online.number} isn&#x27;t a Cash on Delivery order." in n for n in notes)


def test_cancel_orders_asks_first_then_cancels_and_restocks(
    admin_client, admin_user, config, small
):
    cod = order_for([(small, 3)])
    paid = paid_online_order(small, 2)
    assert stock(small) == 5

    page = run_action(admin_client, "cancel_orders", cod, paid, follow=False)

    assert page.status_code == 200
    assert page.templates[0].name == "admin/orders/order/action_confirmation.html"
    content = page.content.decode()
    assert "Cash on Delivery, nothing was paid. 3 jars go back into stock." in content
    assert "It was paid online: refund it instead" in content
    assert "Yes, cancel 1 order" in content
    # Only the order that can be cancelled is sent back with the confirmation.
    assert f'name="_selected_action" value="{cod.pk}"' in content
    assert f'name="_selected_action" value="{paid.pk}"' not in content
    cod.refresh_from_db()
    assert cod.status == "confirmed" and stock(small) == 5

    response = run_action(
        admin_client, "cancel_orders", cod, post="yes", reason="Customer called to cancel"
    )

    cod.refresh_from_db()
    paid.refresh_from_db()
    assert (cod.status, paid.status) == ("cancelled", "confirmed")
    assert stock(small) == 8
    log = cod.status_logs.last()
    assert log.changed_by == admin_user
    assert log.note == "Cancelled by admin@example.com: Customer called to cancel"
    assert "1 order cancelled." in messages_in(response)


def test_cancel_orders_never_cancels_a_paid_online_order(admin_client, config, small):
    paid = paid_online_order(small, 2)

    response = run_action(admin_client, "cancel_orders", paid, post="yes")

    paid.refresh_from_db()
    assert (paid.status, paid.payment_status) == ("confirmed", "paid")
    assert stock(small) == 8
    assert any("It was paid online: refund it instead" in note for note in messages_in(response))


def test_cancel_orders_asks_razorpay_before_cancelling_an_unpaid_online_order(
    admin_client, admin_user, config, small, razorpay_api
):
    paid_meanwhile = order_for([(small, 1)], payment_method="razorpay")
    ensure_razorpay_order(paid_meanwhile)
    unpaid = order_for([(small, 1)], payment_method="razorpay")  # never reached the pay page
    razorpay_api.order.payments.return_value = {
        "entity": "collection",
        "count": 1,
        "items": [
            {
                "id": "pay_Test0000000009",
                "order_id": paid_meanwhile.razorpay_order_id,
                "status": "captured",
                "amount": to_paise(paid_meanwhile.total),
                "currency": "INR",
            }
        ],
    }

    response = run_action(admin_client, "cancel_orders", paid_meanwhile, unpaid, post="yes")

    paid_meanwhile.refresh_from_db()
    unpaid.refresh_from_db()
    assert (paid_meanwhile.status, paid_meanwhile.payment_status) == ("confirmed", "paid")
    assert unpaid.status == "cancelled"
    assert unpaid.status_logs.last().changed_by == admin_user
    notes = messages_in(response)
    assert "1 order cancelled." in notes
    assert any(f"Order {paid_meanwhile.number} was paid after all" in note for note in notes)


def test_cancel_orders_leaves_an_unpaid_order_alone_when_razorpay_cannot_be_asked(
    admin_client, config, small, razorpay_api
):
    order = order_for([(small, 1)], payment_method="razorpay")
    ensure_razorpay_order(order)
    razorpay_api.order.payments.side_effect = requests.exceptions.ConnectTimeout("timed out")

    response = run_action(admin_client, "cancel_orders", order, post="yes")

    order.refresh_from_db()
    assert order.status == "pending_payment"
    assert any("Couldn&#x27;t check the payments" in note for note in messages_in(response))


def test_refund_full_shows_the_total_then_refunds_through_razorpay(
    admin_client, admin_user, config, small, razorpay_api
):
    paid = paid_online_order(small, 2)  # ₹458, stock 10 -> 8
    cod = order_for([(small, 1)])  # stock 8 -> 7

    page = run_action(admin_client, "refund_full", paid, cod, follow=False)

    content = page.content.decode()
    assert "Razorpay will send ₹458 back to 1 customer. This can&#x27;t be undone." in content
    assert "Yes, refund ₹458" in content
    assert "It wasn&#x27;t paid online, so there is nothing to refund through Razorpay." in content
    razorpay_api.payment.refund.assert_not_called()

    razorpay_api.payment.refund.return_value = refund_reply(45800)
    response = run_action(admin_client, "refund_full", paid, post="yes")

    args, _ = razorpay_api.payment.refund.call_args
    assert args == (PAYMENT, {"speed": "normal", "notes": {"order_number": paid.number}})
    paid.refresh_from_db()
    assert (paid.status, paid.payment_status) == ("cancelled", "refunded")
    assert paid.refunded_amount == Decimal("458.00")
    assert stock(small) == 9
    assert paid.status_logs.last().changed_by == admin_user
    assert "Refunded in full from the order list" in paid.admin_note
    assert "1 order refunded in full through Razorpay." in messages_in(response)


def test_export_csv_has_a_bom_and_one_row_per_order(admin_client, config, small, medium):
    first = order_for([(small, 2), (medium, 1)], full_name='=HYPERLINK("http://bad.example")')
    second = order_for([(small, 1)])

    response = run_action(admin_client, "export_csv", first, second, follow=False)

    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"].startswith('attachment; filename="orders-')
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    header = rows[0]
    assert header[:4] == ["Order", "Placed on", "Status", "Payment method"]
    assert [row[0] for row in rows[1:]] == [first.number, second.number]
    row = dict(zip(header, rows[1], strict=True))
    assert row["Items"] == "Mango Pickle (250 g)×2; Mango Pickle (500 g)×1"
    assert row["Jars"] == "3"
    assert row["Customer"] == '\'=HYPERLINK("http://bad.example")'  # never a formula
    assert row["Mobile"] == "9876543210"
    assert row["Address"] == (
        "Flat 4B, Lotus Apartments, Road No. 12, Banjara Hills, Hyderabad, Telangana 500034"
    )
    assert (row["Total"], row["Payment status"], row["Status"]) == (
        str(first.total),
        "To be paid on delivery",
        "Confirmed",
    )


def test_resend_confirmation_email_skips_orders_without_one(
    admin_client, config, small, mailoutbox
):
    confirmed = order_for([(small, 1)])
    unpaid = order_for([(small, 1)], payment_method="razorpay")

    response = run_action(admin_client, "resend_confirmation_email", confirmed, unpaid)

    assert [message.subject for message in mailoutbox] == [
        f"Order {confirmed.number} confirmed | Amma's Pickles"
    ]
    notes = messages_in(response)
    assert "Confirmation emailed again for 1 order." in notes
    assert any(
        f"Order {unpaid.number} is awaiting payment, so there is no confirmation to send." in note
        for note in notes
    )
