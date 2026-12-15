from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from orders.models import Order
from orders.services import mark_paid, mark_payment_failed

from .factories import order_for

pytestmark = pytest.mark.django_db


def age(order, hours):
    Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=hours))


def run(*args):
    out = StringIO()
    call_command("expire_pending_orders", *args, stdout=out)
    return out.getvalue()


def test_cancels_only_old_online_orders_that_were_never_paid(config, small):
    old = order_for([(small, 1)], payment_method="razorpay")
    failed = order_for([(small, 1)], payment_method="razorpay")
    mark_payment_failed(failed, "declined")
    fresh = order_for([(small, 1)], payment_method="razorpay")
    paid = order_for([(small, 1)], payment_method="razorpay")
    mark_paid(paid, "pay_1", "webhook")
    cod = order_for([(small, 1)])
    for order in (old, failed, paid, cod):
        age(order, 49)
    age(fresh, 47)

    output = run("--hours", "48")

    status = dict(Order.objects.values_list("pk", "status"))
    assert status[old.pk] == status[failed.pk] == "cancelled"
    assert status[fresh.pk] == "pending_payment"
    assert status[paid.pk] == status[cod.pk] == "confirmed"
    log = old.status_logs.last()
    assert (log.from_status, log.to_status, log.note) == (
        "pending_payment",
        "cancelled",
        "Payment not received",
    )
    assert f"Cancelled {old.number}" in output
    assert "2 unpaid orders cancelled." in output


def test_dry_run_only_lists_them(config, small):
    old = order_for([(small, 1)], payment_method="razorpay")
    age(old, 72)

    output = run("--hours", "48", "--dry-run")

    assert Order.objects.get(pk=old.pk).status == "pending_payment"
    assert f"Would cancel {old.number}" in output
    assert "1 unpaid order would be cancelled." in output


def test_an_order_paid_meanwhile_is_left_alone(config, small, monkeypatch):
    """The command re-checks each order under its row lock before cancelling it."""
    from orders import services

    order = order_for([(small, 1)], payment_method="razorpay")
    age(order, 72)
    original = services.expire_unpaid_order

    def paid_first(candidate, note="Payment not received"):
        mark_paid(candidate, "pay_late", "webhook")  # lands just before the cancel
        return original(candidate, note)

    monkeypatch.setattr(
        "orders.management.commands.expire_pending_orders.expire_unpaid_order", paid_first
    )

    output = run("--hours", "48")

    assert Order.objects.get(pk=order.pk).status == "confirmed"
    assert "0 unpaid orders cancelled." in output


def test_hours_must_be_one_or_more(db):
    with pytest.raises(CommandError):
        run("--hours", "0")
