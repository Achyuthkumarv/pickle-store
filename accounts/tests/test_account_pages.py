"""The signed-in customer's pages: dashboard, orders, an order, profile."""

from datetime import timedelta

import pytest
from django.utils import timezone

from orders.models import Order, OrderStatus, PaymentMethod
from orders.tests.factories import make_order

from .conftest import make_address

pytestmark = pytest.mark.django_db

PRIVATE_PAGES = [
    "/account/",
    "/account/orders/",
    "/account/orders/PKL-00001/",
    "/account/profile/",
    "/account/addresses/",
    "/account/addresses/add/",
    "/account/addresses/1/edit/",
    "/account/addresses/1/delete/",
    "/account/password_change/",
    "/account/password_change/done/",
]


@pytest.mark.parametrize("url", PRIVATE_PAGES)
def test_account_pages_need_login(client, url):
    response = client.get(url)

    assert response.status_code == 302
    assert response["Location"].startswith(f"/account/login/?next={url}")


@pytest.mark.parametrize("url", ["/account/", "/account/orders/", "/account/profile/"])
def test_account_pages_are_private(client, customer, url):
    client.force_login(customer)

    response = client.get(url)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    assert '<meta name="robots" content="noindex">' in response.content.decode()


def orders_for(user, count, small, **fields):
    """`count` orders for `user`, the newest last; created_at set one day apart."""
    orders = []
    for day in range(count):
        order = make_order([(small, 1)], user=user, **fields)
        Order.objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(days=count - day)
        )
        orders.append(order)
    return orders


# ---------- Dashboard ----------


def test_dashboard_greets_and_shows_recent_orders_and_default_address(
    client, config, customer, other_customer, small
):
    mine = orders_for(customer, 6, small)
    make_order([(small, 3)], user=other_customer)
    make_address(customer, line1="Old Flat 1", is_default=False)
    make_address(customer, line1="Flat 9, Lotus Towers", is_default=True)
    client.force_login(customer)

    response = client.get("/account/")

    content = response.content.decode()
    assert "Hello, Meena" in content
    shown = [order.number for order in response.context["recent_orders"]]
    assert shown == [order.number for order in reversed(mine)][:5]
    assert mine[0].number not in content  # the oldest of six is not in the last five
    assert "All 6 orders" in content
    assert 'href="/account/orders/PKL-' in content
    assert '<span class="status-chip is-confirmed">' in content and "₹199" in content
    assert response.context["default_address"].line1 == "Flat 9, Lotus Towers"
    assert "Flat 9, Lotus Towers" in content
    assert 'method="post" action="/account/logout/"' in content


def test_phones_are_shown_the_same_way_everywhere(client, config, customer, small):
    customer.phone = "9123456789"
    customer.save()
    make_address(customer, phone="9876500001", is_default=True)
    order = make_order([(small, 1)], user=customer, phone="9876500001")
    client.force_login(customer)

    assert "+91 91234 56789" in client.get("/account/").content.decode()
    assert "+91 98765 00001" in client.get("/account/addresses/").content.decode()
    assert "+91 98765 00001" in client.get(f"/account/orders/{order.number}/").content.decode()
    assert "+91 98765 00001" in client.get(order.get_invoice_url()).content.decode()


def test_dashboard_without_orders_explains_guest_orders(client, config, customer):
    client.force_login(customer)

    content = client.get("/account/").content.decode()

    assert "No orders yet" in content
    assert "Those orders aren't linked to your account" in content
    assert 'href="/account/addresses/add/"' in content


# ---------- Orders ----------


def test_orders_list_shows_only_mine_ten_per_page(client, config, customer, other_customer, small):
    mine = orders_for(customer, 12, small)
    theirs = make_order([(small, 1)], user=other_customer)
    guest = make_order([(small, 1)], email="meena@example.com")  # same email, placed as a guest
    client.force_login(customer)

    first = client.get("/account/orders/")
    second = client.get("/account/orders/", {"page": 2})

    assert [o.number for o in first.context["orders"]] == [o.number for o in mine[::-1][:10]]
    assert [o.number for o in second.context["orders"]] == [mine[1].number, mine[0].number]
    content = first.content.decode() + second.content.decode()
    assert theirs.number not in content and guest.number not in content
    assert 'href="/account/orders/?page=2"' in first.content.decode()
    assert "12 orders" in first.content.decode()


def test_status_chips_name_each_state(client, config, customer, small):
    make_order([(small, 1)], user=customer, status=OrderStatus.SHIPPED)
    make_order([(small, 1)], user=customer, status=OrderStatus.CANCELLED)
    make_order(
        [(small, 1)],
        user=customer,
        status=OrderStatus.PENDING_PAYMENT,
        payment_method=PaymentMethod.RAZORPAY,
    )
    client.force_login(customer)

    content = client.get("/account/orders/").content.decode()

    assert '<span class="status-chip is-shipped">' in content
    assert '<span class="status-chip is-cancelled">' in content
    assert "Awaiting payment" in content


def test_my_order_opens_without_the_token(client, config, customer, small):
    order = make_order([(small, 2)], user=customer)
    client.force_login(customer)

    response = client.get(f"/account/orders/{order.number}/")

    assert response.status_code == 200
    assert response.templates[0].name == "orders/detail.html"
    content = response.content.decode()
    assert f"Order {order.number}" in content and "₹398" in content
    assert 'href="/account/orders/">' in content  # back to the list
    # The invoice link works for the owner.
    assert order.get_invoice_url() in content
    assert client.get(order.get_invoice_url()).status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_an_unpaid_order_offers_to_complete_the_payment(client, config, customer, small):
    order = make_order(
        [(small, 1)],
        user=customer,
        status=OrderStatus.PENDING_PAYMENT,
        payment_method=PaymentMethod.RAZORPAY,
    )
    client.force_login(customer)

    content = client.get(f"/account/orders/{order.number}/").content.decode()

    assert f'href="{order.get_pay_url()}"' in content and "Complete payment" in content


def test_other_peoples_orders_are_not_found(client, config, customer, other_customer, small):
    theirs = make_order([(small, 1)], user=other_customer)
    guest = make_order([(small, 1)], email="meena@example.com")
    client.force_login(customer)

    assert client.get(f"/account/orders/{theirs.number}/").status_code == 404
    assert client.get(f"/account/orders/{guest.number}/").status_code == 404
    assert client.get("/account/orders/PKL-99999/").status_code == 404


# ---------- Profile ----------


def test_profile_edits_name_and_mobile(client, customer):
    client.force_login(customer)
    assert client.get("/account/profile/").status_code == 200

    response = client.post(
        "/account/profile/",
        {"first_name": " Meenakshi ", "last_name": "Iyer", "phone": "+91 98765-43210"},
    )

    assert response["Location"] == "/account/"
    customer.refresh_from_db()
    assert (customer.first_name, customer.last_name, customer.phone) == (
        "Meenakshi",
        "Iyer",
        "9876543210",
    )


def test_profile_checks_the_mobile_like_checkout(client, customer):
    client.force_login(customer)

    response = client.post(
        "/account/profile/", {"first_name": "Meena", "last_name": "", "phone": "0123"}
    )

    assert response.status_code == 200
    assert "Enter a 10-digit mobile number" in response.content.decode()
