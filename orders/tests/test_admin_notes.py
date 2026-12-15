"""The order page never writes back what someone else changed while it was open.

Payments, refunds and webhooks write the staff notes (admin_note) and the "needs attention" flag
at any time, so neither is a form field: notes are only ever added (services.add_note), and the
flag has its own buttons. The fields staff can edit carry the value they had when the page was
drawn (core.admin_forms): untouched fields are never saved, and an edit that clashes with a change
made meanwhile comes back for review. Contact details are checked the way checkout checks them.
"""

import csv
import io

import pytest
from django.test import Client

from orders.models import Order
from orders.services import flag_for_attention

from .admin_helpers import CHANGELIST, change_url, messages_in, run_action, step_url
from .factories import order_for

pytestmark = pytest.mark.django_db


def page_data(client, order, **changes):
    """What the order page posts when saved as it was drawn, with `changes` typed in."""
    form = client.get(change_url(order)).context["adminform"].form
    data = {name: form[name].value() or "" for name in form.fields}
    items = list(order.items.all())
    logs = list(order.status_logs.all())
    sent = list(order.whatsapp_messages.all())
    data.update(
        {
            "items-TOTAL_FORMS": str(len(items)),
            "items-INITIAL_FORMS": str(len(items)),
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "status_logs-TOTAL_FORMS": str(len(logs)),
            "status_logs-INITIAL_FORMS": str(len(logs)),
            "status_logs-MIN_NUM_FORMS": "0",
            "status_logs-MAX_NUM_FORMS": "1000",
            # The WhatsApp log section (read-only rows; a browser posts its counts too).
            "whatsapp_messages-TOTAL_FORMS": str(len(sent)),
            "whatsapp_messages-INITIAL_FORMS": str(len(sent)),
            "whatsapp_messages-MIN_NUM_FORMS": "0",
            "whatsapp_messages-MAX_NUM_FORMS": "1000",
            "_continue": "1",
        }
    )
    for index, message in enumerate(sent):
        data[f"whatsapp_messages-{index}-id"] = str(message.pk)
        data[f"whatsapp_messages-{index}-order"] = str(order.pk)
    for index, item in enumerate(items):
        data[f"items-{index}-id"] = str(item.pk)
        data[f"items-{index}-order"] = str(order.pk)
    for index, log in enumerate(logs):
        data[f"status_logs-{index}-id"] = str(log.pk)
        data[f"status_logs-{index}-order"] = str(order.pk)
    data.update(changes)
    return data


def test_saving_the_page_never_clears_a_flag_raised_while_it_was_open(admin_client, config, small):
    order = order_for([(small, 1)])
    data = page_data(admin_client, order, tracking_courier="DTDC", tracking_number="D1234567890")
    # A webhook flags the order after the page was drawn and before it is saved.
    flag_for_attention(order, "Payment amount doesn't match the order.")

    response = admin_client.post(change_url(order), data)

    assert response.status_code == 302, response.context["adminform"].form.errors
    order.refresh_from_db()
    assert (order.tracking_courier, order.tracking_number) == ("DTDC", "D1234567890")
    assert order.needs_attention
    assert "Payment amount doesn't match the order." in order.admin_note


def test_a_note_is_added_with_the_date_and_email_and_keeps_lines_written_meanwhile(
    admin_client, config, small
):
    order = order_for([(small, 1)])
    data = page_data(admin_client, order, new_note="Called the customer.\nWill ship Monday.")
    flag_for_attention(order, "Short of stock: check the shelf.")

    response = admin_client.post(change_url(order), data)

    assert response.status_code == 302
    order.refresh_from_db()
    lines = order.admin_note.splitlines()
    assert "Short of stock: check the shelf." in lines[0]
    assert lines[1].endswith(", admin@example.com] Called the customer.")
    assert lines[2] == "Will ship Monday."
    assert order.needs_attention  # adding a note doesn't touch the flag


def test_an_edit_that_clashes_with_a_change_made_meanwhile_comes_back_for_review(
    admin_client, config, small
):
    order = order_for([(small, 1)])
    data = page_data(admin_client, order, tracking_number="Y2")
    Order.objects.filter(pk=order.pk).update(tracking_number="X1")  # someone else saved

    response = admin_client.post(change_url(order), data)

    assert response.status_code == 200
    errors = response.context["adminform"].form.errors["tracking_number"]
    assert errors == ["Tracking number changed to X1 since you opened this page — please review."]
    order.refresh_from_db()
    assert order.tracking_number == "X1"
    # Saving the page again as it came back means "yes, use mine".
    again = page_data(admin_client, order, tracking_number="Y2")
    assert admin_client.post(change_url(order), again).status_code == 302
    order.refresh_from_db()
    assert order.tracking_number == "Y2"


def test_the_order_page_checks_the_mobile_number_and_pin_code_like_checkout(
    admin_client, config, small
):
    order = order_for([(small, 1)])

    bad = admin_client.post(
        change_url(order), page_data(admin_client, order, phone="=1+1", pincode="abc")
    )
    errors = bad.context["adminform"].form.errors
    assert "phone" in errors and "pincode" in errors

    good = admin_client.post(
        change_url(order),
        page_data(admin_client, order, phone="+91 98450-12345", pincode="५६००३४"),
    )
    assert good.status_code == 302
    order.refresh_from_db()
    assert (order.phone, order.pincode) == ("9845012345", "560034")


def test_flag_and_resolve_buttons(admin_client, admin_user, config, small):
    order = order_for([(small, 1)])

    empty = admin_client.post(step_url(order, "flag"), {"reason": "   "}, follow=True)
    assert messages_in(empty) == ["Please say why the order needs attention."]
    order.refresh_from_db()
    assert not order.needs_attention

    flagged = admin_client.post(
        step_url(order, "flag"), {"reason": "Customer asked to change the address"}, follow=True
    )
    assert messages_in(flagged) == [f"Order {order.number} is flagged for attention."]
    order.refresh_from_db()
    assert order.needs_attention
    assert "Flagged for attention: Customer asked to change the address" in order.admin_note
    event = order.status_logs.last()
    assert event.is_event and event.changed_by == admin_user

    resolved = admin_client.post(
        step_url(order, "resolve"), {"note": "Address updated"}, follow=True
    )
    assert messages_in(resolved) == [f"Order {order.number} is marked as resolved."]
    order.refresh_from_db()
    assert not order.needs_attention
    assert order.admin_note.splitlines()[-1].endswith(
        ", admin@example.com] Marked as resolved: Address updated"
    )
    again = admin_client.post(step_url(order, "resolve"), {}, follow=True)
    assert messages_in(again) == [f"Order {order.number} isn't flagged for attention."]


def test_the_buttons_are_post_only_csrf_protected_and_need_change(
    admin_user, staff_client, django_user_model, config, small
):
    order = order_for([(small, 1)])
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(admin_user)

    assert strict.get(step_url(order, "flag")).status_code == 405
    assert strict.post(step_url(order, "flag"), {"reason": "x"}).status_code == 403

    viewer = django_user_model.objects.create_user("viewer@example.com", "pw", is_staff=True)
    viewer.user_permissions.add(*_perms("view_order"))
    looker = Client()
    looker.force_login(viewer)
    assert looker.post(step_url(order, "flag"), {"reason": "x"}).status_code == 403

    # The Store staff group can change orders, so it can flag and resolve them.
    assert staff_client.post(step_url(order, "flag"), {"reason": "Check"}).status_code == 302
    order.refresh_from_db()
    assert order.needs_attention


def _perms(*codenames):
    from django.contrib.auth.models import Permission

    return Permission.objects.filter(codename__in=codenames)


def test_the_customer_account_link_is_only_for_staff_who_can_open_accounts(
    admin_client, staff_client, customer, config, small
):
    order = order_for([(small, 1)], user=customer)
    link = f'href="/manage/accounts/user/{customer.pk}/change/"'

    assert link in admin_client.get(change_url(order)).content.decode()
    staff_page = staff_client.get(change_url(order)).content.decode()
    assert link not in staff_page
    assert f"Registered customer ({customer.email})" in staff_page


def test_the_spreadsheet_neutralises_a_mobile_number_that_looks_like_a_formula(
    admin_client, config, small
):
    order = order_for([(small, 1)])
    Order.objects.filter(pk=order.pk).update(phone="=1+1")

    response = run_action(admin_client, "export_csv", order, follow=False)

    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[1][rows[0].index("Mobile")] == "'=1+1"


def test_the_order_list_shows_no_payment_method_column(admin_client, config, small):
    order_for([(small, 1)])

    content = admin_client.get(CHANGELIST).content.decode()

    assert "column-payment_method" not in content
    assert "By payment method" in content  # still a filter
