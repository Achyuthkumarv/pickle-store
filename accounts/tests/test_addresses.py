"""The address book: /account/addresses/ and the Address model's one-default rule."""

import pytest
from django.db import IntegrityError, transaction

from accounts.models import Address
from accounts.services import delete_address, remember_address

from .conftest import make_address

pytestmark = pytest.mark.django_db

ADDRESSES = "/account/addresses/"


def address_data(**overrides):
    data = {
        "full_name": "Meena Iyer",
        "phone": "+91 91234-56789",
        "line1": "Flat 4B, Lotus Apartments",
        "line2": "Road No. 12, Banjara Hills",
        "city": "Hyderabad",
        "pincode": "500 034",
        "state": "TS",
    }
    data.update(overrides)
    return data


def defaults(user):
    return list(Address.objects.filter(user=user, is_default=True).values_list("line1", flat=True))


# ---------- Model rules ----------


def test_saving_a_default_clears_the_previous_one(customer):
    first = make_address(customer, line1="First", is_default=True)
    second = make_address(customer, line1="Second", is_default=True)

    first.refresh_from_db()
    assert not first.is_default and second.is_default
    assert defaults(customer) == ["Second"]


def test_defaults_are_per_customer(customer, other_customer):
    make_address(customer, line1="Mine", is_default=True)
    make_address(other_customer, line1="Theirs", is_default=True)

    assert defaults(customer) == ["Mine"] and defaults(other_customer) == ["Theirs"]


def test_the_database_refuses_a_second_default(customer):
    make_address(customer, line1="First", is_default=True)
    second = make_address(customer, line1="Second")

    with pytest.raises(IntegrityError), transaction.atomic():
        Address.objects.filter(pk=second.pk).update(is_default=True)  # around save()


def test_default_comes_first(customer):
    make_address(customer, line1="Older")
    make_address(customer, line1="Default", is_default=True)
    make_address(customer, line1="Newest")

    assert [a.line1 for a in customer.addresses.all()] == ["Default", "Newest", "Older"]


def test_deleting_the_default_hands_it_to_the_newest_address(customer):
    make_address(customer, line1="Older")
    make_address(customer, line1="Newer")
    default = make_address(customer, line1="Default", is_default=True)

    delete_address(default)

    assert defaults(customer) == ["Newer"]


def test_remember_address_keeps_one_copy_and_makes_the_first_default(customer):
    data = {**address_data(), "phone": "9123456789", "pincode": "500034"}

    first = remember_address(customer, data)
    again = remember_address(customer, data)
    other = remember_address(customer, {**data, "line1": "Another flat"})

    assert first == again and first.is_default
    assert not other.is_default
    assert Address.objects.filter(user=customer).count() == 2


# ---------- Pages ----------


def test_list_shows_only_my_addresses(client, customer, other_customer):
    make_address(customer, line1="My flat", is_default=True)
    make_address(other_customer, line1="Their flat", is_default=True)
    client.force_login(customer)

    content = client.get(ADDRESSES).content.decode()

    assert "My flat" in content and "Their flat" not in content
    assert "Default address" in content


def test_adding_the_first_address_makes_it_the_default(client, customer):
    client.force_login(customer)
    page = client.get(f"{ADDRESSES}add/")
    assert "is_default" not in page.context["form"].fields  # no choice to make yet

    response = client.post(f"{ADDRESSES}add/", address_data())

    assert response["Location"] == ADDRESSES
    address = Address.objects.get()
    assert address.user == customer and address.is_default
    # Cleaned exactly like checkout's fields.
    assert address.phone == "9123456789" and address.pincode == "500034"


def test_adding_another_default_moves_the_default(client, customer):
    make_address(customer, line1="Old default", is_default=True)
    client.force_login(customer)

    client.post(f"{ADDRESSES}add/", address_data(line1="New default", is_default="on"))

    assert defaults(customer) == ["New default"]


def test_adding_a_non_default_keeps_the_default(client, customer):
    make_address(customer, line1="Default", is_default=True)
    client.force_login(customer)

    client.post(f"{ADDRESSES}add/", address_data(line1="Office"))

    assert defaults(customer) == ["Default"]


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("pincode", "012345", "Enter a valid 6-digit PIN code."),
        ("phone", "12345", "Enter a 10-digit mobile number"),
        ("state", "XX", "Please choose your state from the list."),
        ("line1", "", "Please enter your flat, house number or building."),
    ],
)
def test_addresses_are_checked_like_checkout(client, customer, field, value, message):
    client.force_login(customer)

    response = client.post(f"{ADDRESSES}add/", address_data(**{field: value}))

    assert response.status_code == 200
    assert message in response.content.decode()
    assert not Address.objects.exists()


def test_editing_my_address(client, customer):
    address = make_address(customer, is_default=True)
    client.force_login(customer)
    page = client.get(f"{ADDRESSES}{address.pk}/edit/")
    assert "is_default" not in page.context["form"].fields  # stays the default

    client.post(f"{ADDRESSES}{address.pk}/edit/", address_data(city="Secunderabad"))

    address.refresh_from_db()
    assert address.city == "Secunderabad" and address.is_default


def test_other_peoples_addresses_are_not_found(client, customer, other_customer):
    theirs = make_address(other_customer, is_default=True)
    client.force_login(customer)

    assert client.get(f"{ADDRESSES}{theirs.pk}/edit/").status_code == 404
    assert client.post(f"{ADDRESSES}{theirs.pk}/edit/", address_data()).status_code == 404
    assert client.get(f"{ADDRESSES}{theirs.pk}/delete/").status_code == 404
    assert client.post(f"{ADDRESSES}{theirs.pk}/delete/").status_code == 404
    assert client.post(f"{ADDRESSES}{theirs.pk}/default/").status_code == 404
    theirs.refresh_from_db()
    assert theirs.city == "Chennai" and theirs.is_default


def test_deleting_asks_first_and_deletes_on_post(client, customer):
    address = make_address(customer, is_default=True)
    client.force_login(customer)

    page = client.get(f"{ADDRESSES}{address.pk}/delete/")
    assert page.status_code == 200 and "Delete this address?" in page.content.decode()
    assert Address.objects.exists()

    response = client.post(f"{ADDRESSES}{address.pk}/delete/")

    assert response["Location"] == ADDRESSES
    assert not Address.objects.exists()


def test_set_default_is_post_only(client, customer):
    make_address(customer, line1="First", is_default=True)
    second = make_address(customer, line1="Second")
    client.force_login(customer)

    assert client.get(f"{ADDRESSES}{second.pk}/default/").status_code == 405
    response = client.post(f"{ADDRESSES}{second.pk}/default/")

    assert response["Location"] == ADDRESSES
    assert defaults(customer) == ["Second"]


def test_address_admin_pages(admin_client, customer):
    address = make_address(customer, is_default=True)

    assert admin_client.get("/manage/accounts/address/").status_code == 200
    assert admin_client.get(f"/manage/accounts/address/{address.pk}/change/").status_code == 200
    user_page = admin_client.get(f"/manage/accounts/user/{customer.pk}/change/").content.decode()
    assert "12 Temple Street" in user_page  # the addresses inline
    assert "None yet" in user_page  # no orders placed while logged in


def test_an_expired_session_on_set_default_returns_to_the_address_book(client, customer):
    address = make_address(customer, is_default=True)

    response = client.post(f"{ADDRESSES}{address.pk}/default/")

    assert response.status_code == 302
    assert response["Location"] == "/account/login/?next=/account/addresses/"


def test_address_form_mistakes_are_in_a_focusable_summary(client, customer):
    client.force_login(customer)

    content = client.post(f"{ADDRESSES}add/", address_data(pincode="12")).content.decode()

    assert 'class="form-errors error-summary" role="alert" tabindex="-1" data-error-summary' in (
        content
    )
    assert '<li><a href="#id_pincode">Enter a valid 6-digit PIN code.</a></li>' in content
    assert "data-one-submit" in content
