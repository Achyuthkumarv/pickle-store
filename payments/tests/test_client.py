from decimal import Decimal

import pytest
import requests
from django.conf import settings
from django.template import Context, RequestContext, Template
from django.test import RequestFactory

from conftest import (
    TEST_RAZORPAY_KEY_ID,
    TEST_RAZORPAY_KEY_SECRET,
    TEST_RAZORPAY_WEBHOOK_SECRET,
    UnpatchedRazorpayCall,
)
from payments import client as payments_client
from payments.client import TIMEOUT, from_paise, get_client, to_paise

pytestmark = pytest.mark.django_db


# ---------- Rupees and paise ----------


def test_amount_is_paise():
    assert to_paise(Decimal("199.50")) == 19950
    assert to_paise(Decimal("0.005")) == 1  # half a paisa rounds up


@pytest.mark.parametrize(
    ("amount", "paise"),
    [
        (Decimal("289.00"), 28900),
        (Decimal("458"), 45800),
        (Decimal("0.004"), 0),
        (Decimal("1234567.89"), 123456789),
        (Decimal("597.30"), 59730),
        (199, 19900),
        ("99.99", 9999),
    ],
)
def test_to_paise(amount, paise):
    assert to_paise(amount) == paise
    assert isinstance(to_paise(amount), int)


def test_to_paise_refuses_floats():
    with pytest.raises(TypeError):
        to_paise(199.5)


@pytest.mark.parametrize(
    ("paise", "rupees"),
    [
        (19950, Decimal("199.50")),
        (1, Decimal("0.01")),
        (0, Decimal("0.00")),
        (45800, Decimal("458")),
    ],
)
def test_from_paise(paise, rupees):
    assert from_paise(paise) == rupees
    assert from_paise(paise).as_tuple().exponent == -2
    assert to_paise(from_paise(paise)) == paise


@pytest.mark.parametrize("value", [199.5, "19950", None, True])
def test_from_paise_only_takes_whole_paise(value):
    with pytest.raises(TypeError):
        from_paise(value)


# ---------- The client ----------


def test_get_client_uses_the_settings_and_a_timeout(monkeypatch):
    seen = {}

    def fake_request(self, method, url, **kwargs):
        seen.update(kwargs, method=method, url=url)
        return "response"

    monkeypatch.setattr(requests.Session, "request", fake_request)
    client = get_client()

    assert client.auth == (settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
    assert isinstance(client.session, payments_client._TimeoutSession)
    assert client.session.get("https://api.razorpay.com/v1/orders") == "response"
    assert seen["timeout"] == TIMEOUT == (6.05, 15)
    client.session.post("https://api.razorpay.com/v1/orders", timeout=3)
    assert seen["timeout"] == 3  # an explicit timeout still wins


# ---------- Tests never reach Razorpay ----------


def test_tests_use_stand_in_keys():
    assert settings.RAZORPAY_KEY_ID == TEST_RAZORPAY_KEY_ID
    assert settings.RAZORPAY_KEY_SECRET == TEST_RAZORPAY_KEY_SECRET
    assert settings.RAZORPAY_WEBHOOK_SECRET == TEST_RAZORPAY_WEBHOOK_SECRET


def test_an_unpatched_razorpay_call_fails_loudly(config, small):
    from orders.tests.factories import order_for
    from payments.services import PaymentGatewayError, ensure_razorpay_order

    with pytest.raises(UnpatchedRazorpayCall, match="patch payments.services.get_client"):
        get_client().order.create({"amount": 100, "currency": "INR", "receipt": "x"})
    order = order_for([(small, 1)], payment_method="razorpay")
    # Not swallowed as a gateway error by the code under test either.
    with pytest.raises(UnpatchedRazorpayCall):
        try:
            ensure_razorpay_order(order)
        except PaymentGatewayError:  # pragma: no cover
            pytest.fail("the safety net was caught as a gateway error")


# ---------- Templates only ever see the key id ----------


def test_context_processor_exposes_only_the_key_id():
    request = RequestFactory().get("/")
    template = Template(
        "{{ razorpay_key_id }}|{{ RAZORPAY_KEY_SECRET }}|{{ razorpay_key_secret }}|"
        "{{ razorpay_webhook_secret }}"
    )

    rendered = template.render(RequestContext(request, {}))

    assert rendered == f"{TEST_RAZORPAY_KEY_ID}|||"
    assert Template("{{ razorpay_key_id }}").render(Context({})) == ""
