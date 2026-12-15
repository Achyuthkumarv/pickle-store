"""Two customers placing orders at the same moment, each in its own thread and database
connection, so the row locks in orders.services really meet (PostgreSQL; SQLite has no row
locks). transaction=True: each thread commits for real instead of inside a test transaction."""

import threading

import pytest
from django.db import connection

from cart.services import billable_lines, cart_lines
from cart.tests.factories import make_cart, make_coupon
from core.models import SiteConfig
from orders.models import Order
from orders.services import OutOfStock, TotalsChanged, create_order_from_cart, quote_checkout

from .factories import checkout_data

pytestmark = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs row locks (SELECT ... FOR UPDATE)"
)


def race(*jobs):
    """Start every job at the same moment in its own thread; return what each one returned."""
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def run(index, job):
        try:
            barrier.wait()
            results[index] = job()
        except Exception as error:  # the outcome under test
            results[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=pair) for pair in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def checkout(cart, key=None):
    return lambda: create_order_from_cart(
        cart, checkout_data(payment_method="cod"), None, config=SiteConfig.get(), expected_key=key
    )


@pytest.mark.django_db(transaction=True)
def test_the_last_jar_is_sold_once(config, small):
    small.stock = 1
    small.save()
    first, second = make_cart(lines=[(small, 1)]), make_cart(lines=[(small, 1)])

    results = race(checkout(first), checkout(second))

    orders = [result for result in results if isinstance(result, Order)]
    refused = [result for result in results if isinstance(result, OutOfStock)]
    assert len(orders) == 1 and len(refused) == 1, results
    small.refresh_from_db()
    assert small.stock == 0
    assert Order.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_last_coupon_use_goes_to_one_order(config, small, medium):
    coupon = make_coupon("LASTONE", value="10.00", usage_limit=1)
    # Different sizes, so only the coupon row lock stands between the two orders.
    first = make_cart(lines=[(small, 2)], coupon=coupon)
    second = make_cart(lines=[(medium, 1)], coupon=coupon)
    keys = [
        quote_checkout(billable_lines(cart_lines(cart)), coupon, SiteConfig.get()).keys["cod"]
        for cart in (first, second)
    ]

    results = race(checkout(first, keys[0]), checkout(second, keys[1]))

    orders = [result for result in results if isinstance(result, Order)]
    refused = [result for result in results if isinstance(result, TotalsChanged)]
    assert len(orders) == 1 and len(refused) == 1, results
    assert orders[0].coupon_code == "LASTONE" and orders[0].discount_amount > 0
    coupon.refresh_from_db()
    assert coupon.used_count == 1


@pytest.mark.django_db(transaction=True)
def test_two_clicks_on_continue_to_payment_make_one_order(config, small):
    cart = make_cart(lines=[(small, 2)])
    key = quote_checkout(billable_lines(cart_lines(cart)), None, SiteConfig.get()).keys["razorpay"]

    def online():
        return create_order_from_cart(
            cart,
            checkout_data(payment_method="razorpay"),
            None,
            config=SiteConfig.get(),
            expected_key=key,
        )

    results = race(online, online)

    assert all(isinstance(result, Order) for result in results), results
    assert results[0].pk == results[1].pk
    assert Order.objects.count() == 1
