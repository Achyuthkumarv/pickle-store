"""The header cart badge (cart.context_processors.cart_summary)."""

import re

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cart.context_processors import cart_summary
from cart.models import Cart, CartItem

from .factories import add, make_cart

pytestmark = pytest.mark.django_db


def badge(client, url="/"):
    content = client.get(url).content.decode()
    return re.search(r'id="cart-count" aria-hidden="true"( hidden)?>([^<]*)<', content).groups()


def guest_request(rf, cart_id=None):
    request = rf.get("/")
    request.user = AnonymousUser()
    request.session = SessionStore()
    if cart_id:
        request.session["cart_id"] = cart_id
    return request


def test_badge_is_hidden_while_the_cart_is_empty(client):
    content = client.get("/").content.decode()

    assert '<span class="cart-count" id="cart-count" aria-hidden="true" hidden>0</span>' in content
    assert '<span class="visually-hidden">, empty</span>' in content
    assert '<a class="cart-link" href="/cart/">' in content


def test_count_matches_the_quantities(client, small, medium):
    add(client, small, 2)
    add(client, medium, 3)

    content = client.get("/shop/").content.decode()

    assert '<span class="cart-count" id="cart-count" aria-hidden="true">5</span>' in content
    assert '<span class="visually-hidden">, 5 items</span>' in content


def test_count_updates_after_every_add_and_remove(client, small, medium):
    assert badge(client) == (" hidden", "0")
    add(client, small, 2)
    assert badge(client) == (None, "2")
    add(client, medium, 1)
    assert badge(client) == (None, "3")
    item = CartItem.objects.get(variant=small)
    client.post(f"/cart/update/{item.pk}/", {"quantity": 1})
    assert badge(client) == (None, "2")
    client.post(f"/cart/remove/{item.pk}/")
    assert badge(client, "/shop/") == (None, "1")


def test_big_counts_are_shortened(client, small):
    add(client, small, 1)
    CartItem.objects.update(quantity=150)

    content = client.get("/").content.decode()

    assert 'aria-hidden="true">99+</span>' in content
    assert ", 150 items</span>" in content


def test_cart_link_is_marked_current_on_the_cart_page(client):
    content = client.get("/cart/").content.decode()

    assert '<a class="cart-link" href="/cart/" aria-current="page">' in content


def test_no_query_and_no_cart_for_a_guest_without_one(rf, django_assert_num_queries):
    request = guest_request(rf)

    with django_assert_num_queries(0):
        assert cart_summary(request)["cart_item_count"]() == 0

    assert Cart.objects.count() == 0
    assert "cart_id" not in request.session


def test_one_aggregate_query_with_a_cart_and_none_until_it_is_used(
    rf, small, medium, django_assert_num_queries
):
    cart = make_cart(lines=[(small, 2), (medium, 1)])
    request = guest_request(rf, cart_id=cart.pk)

    with django_assert_num_queries(0):
        count = cart_summary(request)["cart_item_count"]
    with django_assert_num_queries(1):
        assert count() == 3
        assert count() == 3  # remembered for the rest of the page


def test_pages_without_the_header_never_count_the_cart(admin_client, admin_user, small):
    make_cart(user=admin_user, lines=[(small, 1)])

    with CaptureQueriesContext(connection) as queries:
        response = admin_client.get("/manage/")

    assert response.status_code == 200
    assert not any("cart_cartitem" in query["sql"] for query in queries.captured_queries)
