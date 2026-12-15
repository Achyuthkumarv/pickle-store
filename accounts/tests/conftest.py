"""Fixtures for the accounts tests. The store fixtures (config, mango, small, customer, ...) are
the orders tests' own; every test starts with an empty cache, so the rate limits count from 0."""

import pytest
from django.contrib.auth import get_user_model

from accounts.models import Address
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

PASSWORD = "pickles-4-all"  # the `customer` fixture's password


@pytest.fixture
def other_customer(db):
    return get_user_model().objects.create_user(
        email="ravi@example.com", password="another-Long-passphrase-7", first_name="Ravi"
    )


def make_address(user, **fields):
    values = {
        "full_name": "Meena Iyer",
        "phone": "9123456789",
        "line1": "12 Temple Street",
        "line2": "Mylapore",
        "city": "Chennai",
        "state": "TN",
        "pincode": "600004",
        **fields,
    }
    return Address.objects.create(user=user, **values)
