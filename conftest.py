"""Project-wide pytest fixtures (pytest-django: https://pytest-django.readthedocs.io/)."""

from itertools import count
from unittest.mock import MagicMock

import pytest
import razorpay

# Stand-ins for the Razorpay settings in every test: the real keys in .env are never used here.
TEST_RAZORPAY_KEY_ID = "rzp_test_T3stK3yId0000"
TEST_RAZORPAY_KEY_SECRET = "test-key-secret-not-real"
TEST_RAZORPAY_WEBHOOK_SECRET = "test-webhook-secret-not-real"


class UnpatchedRazorpayCall(BaseException):
    """A test reached the Razorpay API. A BaseException, so no `except Exception` swallows it."""


@pytest.fixture(autouse=True)
def _fast_password_hasher(settings):
    """PBKDF2 is deliberately slow; tests do not need real password hashing strength."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def _razorpay_test_settings(settings):
    settings.RAZORPAY_KEY_ID = TEST_RAZORPAY_KEY_ID
    settings.RAZORPAY_KEY_SECRET = TEST_RAZORPAY_KEY_SECRET
    settings.RAZORPAY_WEBHOOK_SECRET = TEST_RAZORPAY_WEBHOOK_SECRET


@pytest.fixture(autouse=True)
def _no_razorpay_network(monkeypatch):
    """Every HTTP call of the Razorpay SDK goes through razorpay.Client.request
    (razorpay/client.py in 2.0.1); in tests it fails loudly. Patch payments.services.get_client
    (the `razorpay_api` fixture in payments/tests) instead."""

    def refuse(self, method, path, **options):
        raise UnpatchedRazorpayCall(
            f"A test called the Razorpay API ({method.upper()} {path}); patch "
            "payments.services.get_client."
        )

    monkeypatch.setattr("razorpay.client.Client.request", refuse)


@pytest.fixture
def razorpay_api(monkeypatch, settings):
    """The Razorpay client every payments.services call gets: a MagicMock that answers like the API.

    order.create returns a new order_Test... id for the amount asked, utility is the SDK's real
    signature check with the test key secret (local HMAC, no network), and payment.fetch,
    payment.refund and order.all answer whatever a test sets on them.
    """
    api = MagicMock(name="razorpay.Client")
    numbers = count(1)

    def create_order(data, **kwargs):
        return {
            "id": f"order_Test{next(numbers):010d}",
            "entity": "order",
            "amount": data["amount"],
            "amount_paid": 0,
            "amount_due": data["amount"],
            "currency": data["currency"],
            "receipt": data["receipt"],
            "status": "created",
            "attempts": 0,
            "notes": data["notes"],
            "created_at": 1758789990,
        }

    api.order.create.side_effect = create_order
    api.order.payments.return_value = {"entity": "collection", "count": 0, "items": []}
    api.utility = razorpay.Client(
        auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
    ).utility
    monkeypatch.setattr("payments.services.get_client", lambda: api)
    return api
