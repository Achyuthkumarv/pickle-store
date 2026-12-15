"""The order page in the admin: the next-step buttons, the cancel page and the refund page."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.test import Client
from razorpay.errors import BadRequestError

from orders.models import Order
from orders.services import flag_for_attention, hold_payment, transition
from payments.client import to_paise
from payments.services import ensure_razorpay_order

from .admin_helpers import (
    CHANGELIST,
    PAYMENT,
    cancel_url,
    change_url,
    messages_in,
    paid_online_order,
    refund_reply,
    refund_url,
    run_action,
    step_url,
    stock,
)
from .factories import order_for

pytestmark = pytest.mark.django_db


def steps_on(client, order):
    """{key: Step} of the buttons on the order page."""
    return {
        step.key: step for step in client.get(change_url(order)).context["order_panel"]["steps"]
    }


def press(client, order, step, **kwargs):
    response = client.post(step_url(order, step), follow=True, **kwargs)
    order.refresh_from_db()
    return response


# ---------- The next-step panel ----------


def test_a_confirmed_cod_order_offers_its_next_steps_and_contact_links(admin_client, config, small):
    order = order_for([(small, 2)])

    response = admin_client.get(change_url(order))

    steps = {step.key: step for step in response.context["order_panel"]["steps"]}
    assert list(steps) == ["process", "ship", "collect-cash", "cancel"]
    assert steps["process"].tone == "primary"
    assert steps["ship"].blocked == (
        "First type the courier and the tracking number under Fulfilment below and press "
        "“Save shipping details”."
    )
    content = response.content.decode()
    assert f'<form method="post" action="{step_url(order, "process")}" data-submit-once>' in content
    assert 'disabled aria-describedby="step-ship-hint"' in content
    assert f'href="{cancel_url(order)}"' in content
    assert (
        f'href="{order.get_invoice_url()}" target="_blank" rel="noopener">View invoice' in content
    )
    assert f'href="{order.get_absolute_url()}" target="_blank" rel="noopener">View as customer' in (
        content
    )
    assert 'href="tel:+919876543210">Call +91 98765 43210</a>' in content
    assert (
        "https://wa.me/919876543210?text=Hi%20Asha%2C%20this%20is%20Amma%27s%20Pickles%20about"
        f"%20your%20order%20{order.number}." in content
    )
    assert "Refund…" not in content
    assert "Save shipping details" in content


def test_mark_as_shipped_unlocks_once_the_courier_and_tracking_number_are_saved(
    admin_client, config, small
):
    order = order_for([(small, 1)])
    Order.objects.filter(pk=order.pk).update(tracking_courier="DTDC")
    assert steps_on(admin_client, order)["ship"].blocked.startswith(
        "First type the tracking number under Fulfilment"
    )

    Order.objects.filter(pk=order.pk).update(tracking_number="D1234567890")
    ship = steps_on(admin_client, order)["ship"]

    assert ship.blocked == ""
    assert ship.confirm == (
        f"Mark {order.number} as shipped? Asha Rao will be emailed the courier and tracking "
        "number (D1234567890)."
    )


def test_the_fulfilment_save_button_saves_and_stays_on_the_order(admin_client, config, small):
    order = order_for([(small, 1)])
    form = admin_client.get(change_url(order)).context["adminform"].form
    data = {name: form[name].value() or "" for name in form.fields}
    data.update(
        {
            "tracking_courier": "India Post",
            "tracking_number": "EK123456789IN",
            "_continue": "",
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

    response = admin_client.post(change_url(order), data)

    assert response.status_code == 302 and response.url == change_url(order)
    order.refresh_from_db()
    assert (order.tracking_courier, order.tracking_number) == ("India Post", "EK123456789IN")
    assert order.status == "confirmed"  # saving never ships by itself
    assert steps_on(admin_client, order)["ship"].blocked == ""


def test_a_cod_order_from_confirmed_to_cash_collected(
    admin_client, config, small, mailoutbox, django_capture_on_commit_callbacks
):
    order = order_for([(small, 2)])

    with django_capture_on_commit_callbacks(execute=True):
        response = press(admin_client, order, "process")
    assert response.redirect_chain == [(change_url(order), 302)]
    assert messages_in(response) == [f"Order {order.number} is now being processed."]
    assert list(steps_on(admin_client, order)) == ["ship", "collect-cash", "cancel"]

    # Refused on the server too, not only by the disabled button.
    response = press(admin_client, order, "ship")
    assert messages_in(response) == [
        f"Order {order.number} can't be marked as shipped yet: save the courier and the "
        "tracking number on the order page first."
    ]
    assert order.status == "processing"

    Order.objects.filter(pk=order.pk).update(
        tracking_courier="India Post", tracking_number="EK123456789IN"
    )
    with django_capture_on_commit_callbacks(execute=True):
        response = press(admin_client, order, "ship")
    assert order.status == "shipped" and order.shipped_at is not None
    assert messages_in(response) == [
        f"Order {order.number} is marked as shipped. Asha Rao is being emailed the tracking number."
    ]
    [email] = mailoutbox
    assert "Courier: India Post" in email.body and "Tracking number: EK123456789IN" in email.body
    assert list(steps_on(admin_client, order)) == ["deliver", "collect-cash"]

    response = press(admin_client, order, "deliver")
    assert order.status == "delivered" and order.delivered_at is not None
    assert messages_in(response) == [
        f"Order {order.number} is marked as delivered. Remember to mark the cash (₹498) as "
        "collected once you have it."
    ]
    assert list(steps_on(admin_client, order)) == ["collect-cash"]
    assert steps_on(admin_client, order)["collect-cash"].tone == "primary"

    response = press(admin_client, order, "collect-cash")
    assert order.payment_status == "cod_collected"
    assert messages_in(response) == [
        f"Cash of ₹498 recorded as collected for order {order.number}."
    ]
    assert steps_on(admin_client, order) == {}
    history = list(order.status_logs.values_list("to_status", "changed_by__email", "note"))
    assert history == [
        ("confirmed", None, "Order placed (Cash on Delivery)"),
        ("processing", "admin@example.com", "Packing started"),
        ("shipped", "admin@example.com", "Shipped with India Post, tracking number EK123456789IN"),
        ("delivered", "admin@example.com", ""),
        # An event, not a status change: from and to are both "delivered".
        ("delivered", "admin@example.com", "Cash collected (₹498)"),
    ]
    assert [log.is_event for log in order.status_logs.all()] == [False] * 4 + [True]
    page = admin_client.get(change_url(order)).content.decode()
    assert page.count("admin@example.com") >= 3  # the history table names who did each step


def test_a_step_that_does_not_fit_the_status_is_refused_with_a_message(admin_client, config, small):
    order = order_for([(small, 1)])

    response = press(admin_client, order, "deliver")

    assert order.status == "confirmed"
    assert messages_in(response) == [f"Order {order.number} can't go from Confirmed to Delivered."]
    response = press(admin_client, order, "no-such-step")
    assert messages_in(response) == ["That button doesn't exist."]
    online = paid_online_order(small, 1)
    response = press(admin_client, online, "collect-cash")
    assert messages_in(response) == [f"Order {online.number} has no cash payment to collect."]


def test_steps_are_post_only(admin_client, config, small):
    order = order_for([(small, 1)])

    response = admin_client.get(step_url(order, "process"))

    assert response.status_code == 405
    order.refresh_from_db()
    assert order.status == "confirmed"


def test_steps_need_the_csrf_token(admin_user, config, small):
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin_user)
    order = order_for([(small, 1)])

    assert client.post(step_url(order, "process")).status_code == 403
    order.refresh_from_db()
    assert order.status == "confirmed"

    token = client.get(change_url(order)).context["csrf_token"]
    response = client.post(step_url(order, "process"), {"csrfmiddlewaretoken": str(token)})

    assert response.status_code == 302
    order.refresh_from_db()
    assert order.status == "processing"


def test_steps_need_the_change_permission(client, django_user_model, config, small):
    viewer = django_user_model.objects.create_user("viewer@example.com", "pw", is_staff=True)
    viewer.user_permissions.add(Permission.objects.get(codename="view_order"))
    client.force_login(viewer)
    order = order_for([(small, 1)])

    page = client.get(change_url(order))

    assert page.status_code == 200 and page.context["order_panel"]["steps"] == []
    assert client.post(step_url(order, "process")).status_code == 403
    assert client.get(cancel_url(order)).status_code == 403
    assert client.post(cancel_url(order)).status_code == 403
    assert client.get(refund_url(order)).status_code == 403
    order.refresh_from_db()
    assert order.status == "confirmed"


def test_steps_for_a_missing_order_are_404(admin_client, config):
    assert admin_client.post(f"{CHANGELIST}999999/step/process/").status_code == 404
    assert admin_client.get(f"{CHANGELIST}999999/cancel/").status_code == 404
    assert admin_client.get(f"{CHANGELIST}999999/refund/").status_code == 404


def test_the_page_warns_about_an_order_that_needs_attention(admin_client, config, small):
    order = order_for([(small, 1)])
    flag_for_attention(order, "Short of stock: Mango Pickle (250 g) needed 2, only 1 left.")

    content = admin_client.get(change_url(order)).content.decode()

    assert "⚠ This order needs attention." in content
    assert "Short of stock: Mango Pickle (250 g) needed 2, only 1 left." in content
    assert 'class="store-banner__note"' in content


def test_a_payment_being_confirmed_is_explained_and_can_be_checked_with_razorpay(
    admin_client, config, small, razorpay_api
):
    order = order_for([(small, 1)], payment_method="razorpay")
    ensure_razorpay_order(order)
    hold_payment(order, "pay_Test0000000005", "Razorpay has it as 'authorized', not captured.")
    assert order.is_payment_held

    response = admin_client.get(change_url(order))

    content = response.content.decode()
    assert "Payment being confirmed." in content and "pay_Test0000000005" in content
    steps = {step.key: step for step in response.context["order_panel"]["steps"]}
    assert list(steps) == ["check-payment"]  # no cancelling while a payment is being confirmed
    assert steps["check-payment"].tone == "primary"

    razorpay_api.order.payments.return_value = {
        "entity": "collection",
        "count": 1,
        "items": [
            {
                "id": "pay_Test0000000005",
                "order_id": order.razorpay_order_id,
                "status": "captured",
                "amount": to_paise(order.total),
                "currency": "INR",
            }
        ],
    }
    response = press(admin_client, order, "check-payment")

    assert (order.status, order.payment_status) == ("confirmed", "paid")
    assert messages_in(response) == [
        f"Razorpay has the payment: order {order.number} is now paid and confirmed."
    ]


def test_check_payment_says_so_when_nothing_is_paid_yet(admin_client, config, small, razorpay_api):
    reached_pay_page = order_for([(small, 1)], payment_method="razorpay")
    ensure_razorpay_order(reached_pay_page)
    never_paid = order_for([(small, 1)], payment_method="razorpay")

    first = press(admin_client, reached_pay_page, "check-payment")
    second = press(admin_client, never_paid, "check-payment")

    assert messages_in(first) == [
        f"Razorpay has no completed payment for order {reached_pay_page.number} yet."
    ]
    assert messages_in(second)[0].startswith("The customer hasn't reached the payment page")
    assert reached_pay_page.status == never_paid.status == "pending_payment"


# ---------- Cancelling one order ----------


def test_the_cancel_page_asks_then_cancels_and_restocks(admin_client, admin_user, config, small):
    order = order_for([(small, 3)])
    assert stock(small) == 7

    page = admin_client.get(cancel_url(order))

    content = page.content.decode()
    assert page.status_code == 200
    assert "Cash on Delivery, nothing was paid. 3 jars go back into stock." in content
    assert "3 × Mango Pickle (250 g)" in content
    assert f"Yes, cancel order {order.number}" in content
    order.refresh_from_db()
    assert order.status == "confirmed" and stock(small) == 7

    response = admin_client.post(
        cancel_url(order), {"reason": "Customer changed their mind"}, follow=True
    )

    order.refresh_from_db()
    assert order.status == "cancelled" and stock(small) == 10
    log = order.status_logs.last()
    assert (log.changed_by, log.note) == (
        admin_user,
        "Cancelled by admin@example.com: Customer changed their mind",
    )
    assert messages_in(response) == [
        f"Order {order.number} is cancelled and its jars are back in stock."
    ]
    assert response.redirect_chain == [(change_url(order), 302)]


def test_a_paid_online_order_is_refunded_instead_of_cancelled(admin_client, config, small):
    order = paid_online_order(small, 2)

    steps = steps_on(admin_client, order)
    page = admin_client.get(cancel_url(order))
    admin_client.post(cancel_url(order), {"reason": "try anyway"})

    assert "cancel" not in steps and "refund" in steps
    content = page.content.decode()
    assert "This order can't be cancelled." in content
    assert f'href="{refund_url(order)}">Refund it instead…' in content
    order.refresh_from_db()
    assert order.status == "confirmed"


def test_the_cancel_page_cancels_an_unpaid_online_order(admin_client, admin_user, config, small):
    order = order_for([(small, 1)], payment_method="razorpay")

    content = admin_client.get(cancel_url(order)).content.decode()
    admin_client.post(cancel_url(order))  # the reason is optional

    assert "Razorpay is asked first" in content
    order.refresh_from_db()
    assert order.status == "cancelled"
    assert order.status_logs.last().note == "Cancelled by admin@example.com"


# ---------- Refunds ----------


def refund_form(amount, reason="One jar arrived broken", refunded_before="0.00", **extra):
    return {"amount": amount, "reason": reason, "refunded_before": refunded_before, **extra}


def test_the_refund_page_offers_the_balance_and_says_what_happens(admin_client, config, small):
    order = paid_online_order(small, 2)  # ₹458 paid online

    page = admin_client.get(refund_url(order))

    assert page.status_code == 200 and page.context["confirming"] is False
    assert page.context["form"]["amount"].value() == Decimal("458.00")
    content = page.content.decode()
    assert "Can still be refunded</dt><dd><strong>₹458</strong>" in content
    assert (
        "Refund all ₹458:</strong> This refunds the order in full: it is cancelled and 2 jars go"
        in (content)
    )
    assert 'max="458.00"' in content and 'min="1.00"' in content


@pytest.mark.parametrize(
    ("data", "field", "error"),
    [
        (refund_form("500"), "amount", "You can refund at most ₹458 on this order."),
        (refund_form("0.50"), "amount", "The smallest refund is ₹1."),
        (refund_form(""), "amount", "This field is required."),
        (refund_form("100", reason=""), "reason", "This field is required."),
    ],
)
def test_the_refund_form_checks_the_amount_and_reason(
    admin_client, config, small, razorpay_api, data, field, error
):
    order = paid_online_order(small, 2)

    response = admin_client.post(refund_url(order), {**data, "confirm": "yes"})

    assert response.status_code == 200
    assert response.context["form"].errors[field] == [error]
    razorpay_api.payment.refund.assert_not_called()


def test_a_partial_then_a_full_refund_from_the_refund_page(
    admin_client, admin_user, config, small, razorpay_api
):
    order = paid_online_order(small, 2)  # ₹458, stock 10 -> 8

    review = admin_client.post(refund_url(order), refund_form("100"))

    assert review.context["confirming"] is True
    # The confirmation is its own step: its own title, and focus moves to its heading.
    assert review.context["title"] == f"Confirm refund for order {order.number}"
    content = review.content.decode()
    assert "Refund ₹100 to Asha Rao?" in content
    assert 'id="store-confirm-heading" tabindex="-1" data-autofocus' in content
    assert (
        "This is a partial refund: the payment stays “Paid” and the order keeps its status. "
        "₹358 can still be refunded later." in content
    )
    razorpay_api.payment.refund.assert_not_called()
    back = admin_client.post(refund_url(order), refund_form("100", edit="yes"))
    assert back.context["confirming"] is False

    razorpay_api.payment.refund.return_value = refund_reply(10000)
    done = admin_client.post(refund_url(order), refund_form("100", confirm="yes"), follow=True)

    args, kwargs = razorpay_api.payment.refund.call_args
    assert args[0] == PAYMENT and args[1]["amount"] == 10000
    order.refresh_from_db()
    assert (order.status, order.payment_status) == ("confirmed", "paid")
    assert order.refunded_amount == Decimal("100.00")
    assert "requested by admin@example.com: One jar arrived broken." in order.admin_note
    assert done.redirect_chain == [(change_url(order), 302)]
    assert messages_in(done) == [
        f"Refunded ₹100 for order {order.number} through Razorpay (refund "
        "rfnd_Test0000000001). The bank returns it to the customer in a few working days."
    ]

    # The rest: the page now offers ₹358, and a full refund cancels the order and restocks it.
    assert admin_client.get(refund_url(order)).context["form"]["amount"].value() == Decimal(
        "358.00"
    )
    review = admin_client.post(refund_url(order), refund_form("358", refunded_before="100.00"))
    assert "it is cancelled and 2 jars go back into stock." in review.content.decode()
    razorpay_api.payment.refund.return_value = refund_reply(35800, "rfnd_Test0000000002")
    admin_client.post(
        refund_url(order), refund_form("358", refunded_before="100.00", confirm="yes")
    )

    order.refresh_from_db()
    assert (order.status, order.payment_status) == ("cancelled", "refunded")
    assert order.refunded_amount == Decimal("458.00") and stock(small) == 10
    assert order.status_logs.last().changed_by == admin_user
    assert steps_on(admin_client, order) == {}  # nothing left to do


def test_a_razorpay_refusal_is_shown_in_its_own_words(admin_client, config, small, razorpay_api):
    order = paid_online_order(small, 2)
    razorpay_api.payment.refund.side_effect = BadRequestError("The amount must be atleast INR 1.00")

    response = admin_client.post(refund_url(order), refund_form("100", confirm="yes"))

    assert response.status_code == 200
    assert "Razorpay refused the refund: The amount must be atleast INR 1.00" in (
        response.content.decode()
    )
    order.refresh_from_db()
    assert order.refunded_amount == 0 and order.payment_status == "paid"


def test_a_double_click_on_refund_pays_out_once(admin_client, config, small, razorpay_api):
    order = paid_online_order(small, 2)
    razorpay_api.payment.refund.return_value = refund_reply(10000)
    data = refund_form("100", confirm="yes")

    first = admin_client.post(refund_url(order), data, follow=True)
    second = admin_client.post(refund_url(order), data, follow=True)

    assert messages_in(first)[0].startswith("Refunded ₹100 for order")

    assert razorpay_api.payment.refund.call_count == 1
    order.refresh_from_db()
    assert order.refunded_amount == Decimal("100.00")
    assert messages_in(second) == [
        f"Order {order.number} was refunded meanwhile (₹100 so far). Check the amounts and try "
        "again."
    ]
    assert second.redirect_chain == [(refund_url(order), 302)]


def test_only_paid_online_orders_with_a_balance_can_be_refunded(
    admin_client, config, small, razorpay_api
):
    cod = order_for([(small, 1)])

    response = admin_client.get(refund_url(cod), follow=True)

    assert response.redirect_chain == [(change_url(cod), 302)]
    assert messages_in(response) == [
        f"Order {cod.number} can't be refunded: It wasn't paid online, so there is nothing to "
        "refund through Razorpay."
    ]
    admin_client.post(refund_url(cod), refund_form("100", confirm="yes"))
    razorpay_api.payment.refund.assert_not_called()


def test_a_shipped_order_refunded_in_full_keeps_its_status_and_stock(
    admin_client, config, small, razorpay_api
):
    order = transition(paid_online_order(small, 2), "shipped")

    review = admin_client.post(refund_url(order), refund_form("458"))
    razorpay_api.payment.refund.return_value = refund_reply(45800)
    admin_client.post(refund_url(order), refund_form("458", confirm="yes"))

    assert (
        "The order stays shipped and stock doesn&#x27;t change (the jars are with the customer)."
        in review.content.decode()
    )
    order.refresh_from_db()
    assert (order.status, order.payment_status) == ("shipped", "refunded")
    assert stock(small) == 8


def test_the_bulk_cancel_page_says_customers_are_not_emailed(admin_client, config, small):
    order = order_for([(small, 1)])

    response = run_action(admin_client, "cancel_orders", order)

    content = response.content.decode()
    assert "customers are not emailed automatically: let them know yourself" in content
    order.refresh_from_db()
    assert order.status == "confirmed"  # nothing happens until the page is confirmed
