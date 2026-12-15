"""Query ceilings for the order pages (Phase 8 audits the rest of the site)."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cart.tests.factories import add
from catalog.tests.factories import make_image, make_product

from .factories import order_for

pytestmark = pytest.mark.django_db


def count_queries(client, url):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)
    assert response.status_code == 200
    return len(queries)


def test_checkout_page_queries_do_not_grow_with_the_cart(client, config, small, medium, large):
    for variant in (small, medium):
        add(client, variant, 1)
    make_image(small.product)
    few = count_queries(client, "/checkout/")
    for number in range(3):
        extra = make_product(f"Pickle {number}")
        make_image(extra)
        add(client, extra.variants.get(), 1)
    add(client, large, 1)

    many = count_queries(client, "/checkout/")

    assert many == few
    assert many <= 12


def test_order_page_queries_do_not_grow_with_the_items(client, config, small, medium):
    make_image(small.product)
    one = order_for([(small, 1)])
    few = count_queries(client, one.get_absolute_url())
    lines = [(small, 1), (medium, 1)]
    for number in range(3):
        extra = make_product(f"Pickle {number}")
        make_image(extra)
        lines.append((extra.variants.get(), 1))

    many = count_queries(client, order_for(lines).get_absolute_url())

    assert many == few
    assert many <= 8


def post_count(client, lines, payment_method):
    """Queries for one checkout POST of a cart with `lines` sizes (each with two photos)."""
    from .test_checkout import page_keys, post_checkout

    for number in range(lines):
        product = make_product(f"Pickle {lines}-{number}-{payment_method}")
        make_image(product)
        make_image(product)
        add(client, product.variants.get(), 2)
    keys = page_keys(client)
    with CaptureQueriesContext(connection) as queries:
        response = post_checkout(client, payment_method, keys=keys)
    assert response.status_code == 302, response.content.decode()[:500]
    return len(queries)


@pytest.mark.parametrize("payment_method", ["cod", "razorpay"])
def test_checkout_post_queries_do_not_grow_with_the_cart(config, payment_method):
    from django.test import Client

    one = post_count(Client(), 1, payment_method)
    six = post_count(Client(), 6, payment_method)

    assert one == six, (one, six)
