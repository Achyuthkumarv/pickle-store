"""What a "Store staff" member (accounts setup_staff_group) can and can't do with orders."""

import pytest

from core.models import SiteConfig
from orders.models import Order

from .admin_helpers import (
    CHANGELIST,
    change_url,
    messages_in,
    paid_online_order,
    refund_url,
    run_action,
    step_url,
)
from .factories import order_for

pytestmark = pytest.mark.django_db


def test_staff_can_ship_an_order_but_not_refund_one(
    staff_client,
    staff_user,
    config,
    small,
    razorpay_api,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    order = paid_online_order(small, 2)
    Order.objects.filter(pk=order.pk).update(tracking_courier="DTDC", tracking_number="D987654321")

    page = staff_client.get(change_url(order))
    assert page.status_code == 200
    steps = [step.key for step in page.context["order_panel"]["steps"]]
    assert steps == ["process", "ship"]  # no "Refund…" and no "Cancel order…" (paid online)
    assert "Refund…" not in page.content.decode()

    with django_capture_on_commit_callbacks(execute=True):
        response = staff_client.post(step_url(order, "ship"), follow=True)

    order.refresh_from_db()
    assert order.status == "shipped"
    assert order.status_logs.last().changed_by == staff_user
    assert len(mailoutbox) == 1 and "D987654321" in mailoutbox[0].body
    assert messages_in(response)[0].startswith(f"Order {order.number} is marked as shipped.")

    # The refund page and the refund action are closed to staff.
    assert staff_client.get(refund_url(order)).status_code == 403
    assert (
        staff_client.post(refund_url(order), {"amount": "100", "confirm": "yes"}).status_code == 403
    )
    actions = [
        name
        for name, _ in staff_client.get(CHANGELIST).context["action_form"].fields["action"].choices
    ]
    assert "refund_full" not in actions
    assert {"mark_shipped", "cancel_orders", "export_csv"} <= set(actions)
    response = run_action(staff_client, "refund_full", order, post="yes")
    assert "No action selected." in messages_in(response)
    razorpay_api.payment.refund.assert_not_called()
    order.refresh_from_db()
    assert order.payment_status == "paid" and order.refunded_amount == 0


def test_staff_can_cancel_a_cod_order_but_never_delete_one(staff_client, config, small):
    order = order_for([(small, 1)])

    staff_client.post(f"{CHANGELIST}{order.pk}/cancel/", {"reason": "Duplicate order"})

    order.refresh_from_db()
    assert order.status == "cancelled"
    assert staff_client.post(f"{CHANGELIST}{order.pk}/delete/").status_code == 403
    assert Order.objects.filter(pk=order.pk).exists()


def test_staff_can_not_manage_users_or_store_settings(staff_client, staff_user):
    SiteConfig.get()

    assert staff_client.get("/manage/accounts/user/").status_code == 403
    assert staff_client.get(f"/manage/accounts/user/{staff_user.pk}/change/").status_code == 403
    assert staff_client.get("/manage/core/siteconfig/1/change/").status_code == 403
    assert staff_client.get("/manage/auth/group/").status_code == 403
    assert staff_client.get("/manage/payments/webhookevent/").status_code == 403
    # What they do use.
    for url in (
        "/manage/",
        CHANGELIST,
        "/manage/catalog/variant/",
        "/manage/catalog/product/",
        "/manage/catalog/review/",
        "/manage/core/contactmessage/",
        "/manage/cart/coupon/",
        "/manage/notifications/whatsappreply/",
    ):
        assert staff_client.get(url).status_code == 200, url
    labels = [app["app_label"] for app in staff_client.get("/manage/").context["app_list"]]
    assert labels == ["orders", "notifications", "catalog", "cart", "core"]
