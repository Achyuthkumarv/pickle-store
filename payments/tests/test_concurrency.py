"""Two requests for the same order at the same moment, each in its own thread and database
connection, so the row locks really meet (PostgreSQL; SQLite has no row locks). The helper and
the pattern come from orders/tests/test_concurrency.py."""

import json
import threading
import time
from itertools import count

import pytest
from django.db import connection
from django.test import Client

from orders.models import Order, OrderStatus, OrderStatusLog
from orders.tests.factories import order_for
from orders.tests.test_concurrency import race
from payments.models import WebhookEvent
from payments.services import ensure_razorpay_order

from .factories import payment_entity, payment_event, post_webhook

pytestmark = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs row locks (SELECT ... FOR UPDATE)"
)


class SlowOrders:
    """client.order.create that takes a moment, like the real API, and counts its calls."""

    def __init__(self):
        self.calls = 0
        self.numbers = count(1)
        self.lock = threading.Lock()

    def create(self, data, **kwargs):
        with self.lock:
            self.calls += 1
            number = next(self.numbers)
        time.sleep(0.3)
        return {"id": f"order_Race{number:010d}", "amount": data["amount"], "status": "created"}


@pytest.mark.django_db(transaction=True)
def test_two_pay_page_loads_create_one_razorpay_order(config, small, razorpay_api):
    orders = SlowOrders()
    razorpay_api.order = orders
    order = order_for([(small, 1)], payment_method="razorpay")

    results = race(
        lambda: ensure_razorpay_order(Order.objects.get(pk=order.pk)),
        lambda: ensure_razorpay_order(Order.objects.get(pk=order.pk)),
    )

    assert results == ["order_Race0000000001", "order_Race0000000001"], results
    assert orders.calls == 1
    order.refresh_from_db()
    assert order.razorpay_order_id == "order_Race0000000001"


@pytest.mark.django_db(transaction=True)
def test_the_same_webhook_delivered_twice_at_once_is_processed_once(config, small, razorpay_api):
    order = order_for([(small, 2)], payment_method="razorpay")
    ensure_razorpay_order(order)
    body = json.dumps(payment_event("payment.captured", payment_entity(order)))

    def deliver():
        return post_webhook(Client(), None, body=body, event_id="evt_Race0000000001").status_code

    results = race(deliver, deliver)

    assert results == [200, 200], results
    assert WebhookEvent.objects.get().processed
    small.refresh_from_db()
    assert small.stock == 8
    assert OrderStatusLog.objects.filter(order=order, to_status=OrderStatus.CONFIRMED).count() == 1
