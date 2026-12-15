"""A guest's cart follows them when they log in (PLAN.md: "merged on login")."""

import logging
import re

import pytest
from django.contrib.auth import get_user_model

from cart.models import Cart

from .factories import add, make_cart

pytestmark = pytest.mark.django_db

PASSWORD = "a-long-test-password"


@pytest.fixture
def customer():
    return get_user_model().objects.create_user("asha@example.com", PASSWORD)


def quantities(cart):
    return {item.variant.size_label: item.quantity for item in cart.items.select_related("variant")}


def badge(client):
    """The number in the header cart badge."""
    content = client.get("/").content.decode()
    return re.search(r'id="cart-count" aria-hidden="true"(?: hidden)?>([^<]*)<', content).group(1)


def test_login_merges_the_guest_cart_into_the_customers_cart(client, customer, small, large):
    own = make_cart(user=customer, lines=[(large, 1)])
    add(client, small, 2)
    add(client, large, 1)
    guest = Cart.objects.get(user__isnull=True)

    client.force_login(customer)  # login() sends user_logged_in

    assert not Cart.objects.filter(pk=guest.pk).exists()
    assert client.session["cart_id"] == own.pk
    assert quantities(own) == {"1 kg": 2, "250 g": 2}
    page = client.get("/cart/")
    assert [item.variant.size_label for item in page.context["items"]] == ["1 kg", "250 g"]
    assert badge(client) == "4"


def test_a_customer_without_a_cart_simply_takes_over_the_guest_cart(client, customer, small):
    add(client, small, 3)
    guest = Cart.objects.get()

    client.force_login(customer)

    guest.refresh_from_db()
    assert guest.user == customer
    assert client.session["cart_id"] == guest.pk
    assert badge(client) == "3"


def test_logging_in_through_the_admin_keeps_the_cart(client, small, django_user_model):
    owner = django_user_model.objects.create_superuser("owner@example.com", PASSWORD)
    add(client, small, 2)
    assert badge(client) == "2"

    response = client.post(
        "/manage/login/?next=/manage/", {"username": "owner@example.com", "password": PASSWORD}
    )

    assert response.status_code == 302
    assert Cart.objects.get().user == owner
    assert badge(client) == "2"
    assert quantities(client.get("/cart/").context["cart"]) == {"250 g": 2}


def test_logging_out_leaves_an_empty_guest_cart_and_keeps_the_customers(client, customer, small):
    client.force_login(customer)
    add(client, small, 2)

    client.logout()  # flushes the session, as the Phase 6 logout view will

    assert badge(client) == "0"
    assert Cart.objects.get().user == customer
    client.force_login(customer)
    assert badge(client) == "2"


def test_customers_add_to_their_own_cart(client, customer, small):
    client.force_login(customer)

    add(client, small, 1)

    assert Cart.objects.get().user == customer
    assert badge(client) == "1"


def test_a_failed_merge_never_blocks_login(client, customer, small, monkeypatch, caplog):
    add(client, small, 1)

    def broken_merge(session, user):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr("cart.signals.merge_guest_cart_on_login", broken_merge)
    with caplog.at_level(logging.ERROR, logger="cart.signals"):
        client.force_login(customer)

    assert client.session["_auth_user_id"] == str(customer.pk)
    assert "Could not merge the guest cart" in caplog.text
