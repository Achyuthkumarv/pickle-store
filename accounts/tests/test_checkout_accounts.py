"""Checkout with an account: saved addresses, "Save this address", Order.user and the links
between checkout, the order page and the account."""

import json
import re

import pytest

from accounts.models import Address
from cart.tests.factories import add
from orders.models import Order
from orders.tests.factories import CHECKOUT_DATA

from .conftest import PASSWORD, make_address

pytestmark = pytest.mark.django_db

CHECKOUT = "/checkout/"


def page_keys(client):
    content = client.get(CHECKOUT).content.decode()
    return dict(re.findall(r'name="checkout_key_(\w+)" value="([0-9a-f]+)"', content))


def place(client, payment_method="cod", **fields):
    """POST checkout the way the page does (its keys, the typed details, `fields` on top)."""
    keys = page_keys(client)
    data = {
        **CHECKOUT_DATA,
        "payment_method": payment_method,
        **{f"checkout_key_{method}": key for method, key in keys.items()},
        **fields,
    }
    return client.post(CHECKOUT, {k: v for k, v in data.items() if v is not None})


def delivery(order):
    return {name: getattr(order, name) for name in Address.CHECKOUT_FIELDS}


# ---------- Guests ----------


def test_guests_are_offered_to_log_in_and_come_back(client, config, small):
    add(client, small, 1)

    content = client.get(CHECKOUT).content.decode()

    assert 'href="/account/login/?next=/checkout/">Log in</a>' in content
    assert 'name="address_id"' not in content and 'name="save_address"' not in content


def test_logging_in_from_checkout_returns_there_with_the_cart(client, config, customer, small):
    add(client, small, 2)

    response = client.post(
        "/account/login/?next=/checkout/",
        {"username": "meena@example.com", "password": PASSWORD, "next": "/checkout/"},
    )

    assert response["Location"] == "/checkout/"
    page = client.get(CHECKOUT)
    assert page.status_code == 200 and page.context["item_count"] == 2


def test_guest_orders_have_no_user_and_offer_an_account(client, config, small):
    add(client, small, 1)

    response = place(client)

    order = Order.objects.get()
    assert order.user is None
    content = client.get(response["Location"]).content.decode()
    assert 'href="/account/register/?email=asha%40example.com">Create an account</a>' in content


# ---------- Signed in ----------


def test_saved_addresses_are_offered_with_the_default_chosen(client, config, customer, small):
    make_address(customer, line1="Office, 5th floor", full_name="Meena (office)")
    home = make_address(customer, line1="12 Temple Street", is_default=True)
    client.force_login(customer)
    add(client, small, 1)

    response = client.get(CHECKOUT)

    form = response.context["form"]
    assert form["address_id"].value() == str(home.pk)
    assert form["line1"].value() == "12 Temple Street"
    assert form["full_name"].value() == "Meena Iyer" and form["phone"].value() == "9123456789"
    assert form["email"].value() == "meena@example.com"
    content = response.content.decode()
    assert f'value="{home.pk}"' in content and "Office, 5th floor" in content
    assert 'value="new"' in content  # "A new address"
    assert 'class="new-address is-collapsed"' in content  # folded away while JS runs
    data = json.loads(
        re.search(
            r'id="saved-addresses-data" type="application/json">(.*?)</script>', content
        ).group(1)
    )
    assert data[str(home.pk)]["pincode"] == "600004"
    # Not ticked: they have addresses already.
    assert form["save_address"].value() is False


def test_a_chosen_saved_address_is_copied_into_the_order(client, config, customer, small):
    office = make_address(customer, full_name="Meena at work", line1="Tidel Park", pincode="600113")
    client.force_login(customer)
    add(client, small, 1)

    # Whatever the fields say, the chosen address decides.
    response = place(client, address_id=str(office.pk), line1="Typed line", save_address="on")

    order = Order.objects.get()
    assert response.status_code == 302
    assert delivery(order) == office.checkout_data()
    assert order.email == "asha@example.com"  # contact email as posted
    assert order.user == customer
    assert Address.objects.filter(user=customer).count() == 1  # nothing new saved


def test_someone_elses_address_id_is_refused(client, config, customer, other_customer, small):
    theirs = make_address(other_customer, line1="Their secret address")
    make_address(customer, is_default=True)
    client.force_login(customer)
    add(client, small, 1)

    response = place(client, address_id=str(theirs.pk))

    assert response.status_code == 200
    assert "Please choose one of your saved addresses or a new address." in (
        response.content.decode()
    )
    assert not Order.objects.exists()
    assert "Their secret address" not in response.content.decode()


def test_a_new_address_can_be_saved_to_the_account(client, config, customer, small):
    make_address(customer, is_default=True)
    client.force_login(customer)
    add(client, small, 1)

    place(client, address_id="new", save_address="on", phone="+91 98765 43210")

    order = Order.objects.get()
    assert order.line1 == CHECKOUT_DATA["line1"] and order.user == customer
    saved = Address.objects.get(user=customer, line1=CHECKOUT_DATA["line1"])
    assert saved.phone == "9876543210" and not saved.is_default
    assert Address.objects.filter(user=customer).count() == 2


def test_the_first_saved_address_becomes_the_default(client, config, customer, small):
    client.force_login(customer)
    add(client, small, 1)
    form = client.get(CHECKOUT).context["form"]
    assert "address_id" not in form.fields  # nothing saved yet
    assert form["save_address"].value() is True  # ticked for a first address

    place(client, save_address="on")

    address = Address.objects.get()
    assert address.user == customer and address.is_default
    assert address.checkout_data() == delivery(Order.objects.get())


def test_nothing_is_saved_without_the_tick(client, config, customer, small):
    client.force_login(customer)
    add(client, small, 1)

    place(client)  # save_address left out: an unticked box

    assert Order.objects.get().user == customer
    assert not Address.objects.exists()


def test_the_same_address_is_saved_once(client, config, customer, small):
    client.force_login(customer)
    for _ in range(2):
        add(client, small, 1)
        place(client, save_address="on", address_id="new")

    assert Order.objects.count() == 2
    assert Address.objects.count() == 1


def test_online_orders_save_the_address_too(client, config, customer, small):
    client.force_login(customer)
    add(client, small, 1)

    response = place(client, payment_method="razorpay", save_address="on")

    order = Order.objects.get()
    assert response["Location"] == order.get_pay_url()
    assert order.user == customer
    assert Address.objects.filter(user=customer, line1=CHECKOUT_DATA["line1"]).exists()


def test_an_order_placed_while_logged_in_is_in_my_orders(client, config, customer, small):
    client.force_login(customer)
    add(client, small, 1)

    response = place(client)

    order = Order.objects.get()
    content = client.get(response["Location"]).content.decode()
    assert 'You\'ll also find it under <a href="/account/orders/">My orders</a>' in content
    assert "Create an account" not in content
    listed = client.get("/account/orders/").context["orders"]
    assert [o.number for o in listed] == [order.number]
    assert client.get(f"/account/orders/{order.number}/").status_code == 200


def test_errors_in_a_copied_address_open_the_fields(client, config, customer, small):
    # Saved before the rules changed, say: its PIN code no longer passes.
    broken = make_address(customer, pincode="000000", is_default=True)
    client.force_login(customer)
    add(client, small, 1)

    response = place(client, address_id=str(broken.pk))

    assert response.status_code == 200
    content = response.content.decode()
    assert "Enter a valid 6-digit PIN code." in content
    assert 'class="new-address"' in content  # not folded away: the error must be seen
    assert not Order.objects.exists()
