"""Fixtures for the payments tests. The store fixtures (config, mango, small, ...) are the orders
tests' own; the Razorpay API is always the `razorpay_api` fake (conftest.py at the root), never
the network."""

import pytest

from cart.tests.factories import make_cart
from orders.services import create_order_from_cart
from orders.tests.conftest import (  # noqa: F401 (fixtures used by the tests in this folder)
    _empty_cache,
    _site_url,
    _temporary_media_root,
    config,
    customer,
    large,
    mango,
    medium,
    small,
)
from orders.tests.factories import checkout_data
from payments.services import ensure_razorpay_order


@pytest.fixture
def online_order(request, razorpay_api):
    """An online order for 2 × Mango Pickle 250 g (₹398 + ₹60 delivery = ₹458), from its own cart,
    with its Razorpay order created (as the pay page does). Uses the `config` and `small`
    fixtures."""
    store = request.getfixturevalue("config")
    jar = request.getfixturevalue("small")
    cart = make_cart(lines=[(jar, 2)])
    data = checkout_data(payment_method="razorpay")
    order = create_order_from_cart(cart, data, None, config=store)
    ensure_razorpay_order(order)
    return order
