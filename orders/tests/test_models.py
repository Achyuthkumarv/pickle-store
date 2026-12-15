import re
import uuid

import pytest

from orders.constants import INDIAN_STATES, STATES, UNION_TERRITORIES
from orders.models import OrderStatus, OrderStatusLog, PaymentMethod, PaymentStatus

from .factories import make_order

pytestmark = pytest.mark.django_db


def test_all_28_states_and_8_union_territories_in_alphabetical_order():
    assert len(STATES) == 28
    assert len(UNION_TERRITORIES) == 8
    codes = [code for code, _name in INDIAN_STATES]
    assert len(set(codes)) == 36
    names = [name for _code, name in INDIAN_STATES]
    assert names == sorted(names)
    # Current ISO 3166-2:IN codes, not the retired CT/OR/TG/UT/DN/DD.
    assert {"CG", "OD", "TS", "UK", "DH"} <= set(codes)
    assert not {"CT", "OR", "TG", "UT", "DN", "DD"} & set(codes)


def test_number_and_links(small):
    order = make_order([(small, 1)])

    assert re.fullmatch(r"PKL-\d{5,}", order.number)
    assert order.number == f"PKL-{order.pk:05d}"
    assert str(order) == order.number
    assert isinstance(order.access_token, uuid.UUID)
    token = order.access_token
    assert order.get_absolute_url() == f"/orders/{order.number}/{token}/"
    assert order.get_pay_url() == f"/checkout/pay/{order.number}/{token}/"
    assert order.get_invoice_url() == f"/orders/{order.number}/{token}/invoice/"


def test_every_order_gets_its_own_secret_token(small):
    assert make_order([(small, 1)]).access_token != make_order([(small, 1)]).access_token


def test_address_phone_and_name_helpers(small):
    order = make_order([(small, 1)], line2="Road No. 12", full_name="  Asha  Rao ")

    assert order.shipping_address_lines == [
        "  Asha  Rao ",
        "Flat 4B, Lotus Apartments",
        "Road No. 12",
        "Hyderabad, Telangana 500034",
    ]
    assert order.first_name == "Asha"
    assert order.phone_display == "+91 98765 43210"
    assert make_order([(small, 1)], line2="").shipping_address_lines[-1] == (
        "Hyderabad, Telangana 500034"
    )


@pytest.mark.parametrize(
    "method, payment_status, status, summary",
    [
        ("cod", "cod_pending", "confirmed", "Cash on Delivery · pay when your order arrives"),
        ("cod", "cod_collected", "delivered", "Cash on Delivery · paid"),
        ("razorpay", "pending", "pending_payment", "Online payment · awaiting payment"),
        ("razorpay", "failed", "pending_payment", "Online payment · last attempt failed"),
        ("razorpay", "paid", "confirmed", "Paid online"),
        ("razorpay", "refunded", "cancelled", "Refunded"),
        ("none", "paid", "confirmed", "No payment due"),
    ],
)
def test_payment_in_plain_words(small, method, payment_status, status, summary):
    order = make_order(
        [(small, 1)], payment_method=method, payment_status=payment_status, status=status
    )

    assert order.payment_summary == summary


def test_retrying_payment_is_only_for_online_orders_waiting_for_it(small):
    waiting = make_order(
        [(small, 1)], payment_method=PaymentMethod.RAZORPAY, status=OrderStatus.PENDING_PAYMENT
    )
    failed = make_order(
        [(small, 1)],
        payment_method=PaymentMethod.RAZORPAY,
        payment_status=PaymentStatus.FAILED,
        status=OrderStatus.PENDING_PAYMENT,
    )
    paid = make_order(
        [(small, 1)],
        payment_method=PaymentMethod.RAZORPAY,
        payment_status=PaymentStatus.PAID,
        status=OrderStatus.CONFIRMED,
    )
    cod = make_order([(small, 1)])

    assert waiting.can_retry_payment and failed.can_retry_payment
    assert not paid.can_retry_payment and not cod.can_retry_payment
    assert paid.is_paid and not waiting.is_paid and not cod.is_paid
    assert not waiting.has_invoice and paid.has_invoice and cod.has_invoice


def test_status_log_reads_well(small):
    order = make_order([(small, 1)])
    log = OrderStatusLog.objects.create(order=order, from_status="", to_status="confirmed")

    assert str(log) == f"{order.number}: New → Confirmed"


@pytest.mark.parametrize(
    "site_url, warned",
    [
        ("https://amma-pickles.in", False),
        ("http://amma-pickles.in", True),
        ("http://localhost:8000", True),
        ("", True),
    ],
)
def test_deploy_check_wants_the_public_https_site_url(settings, site_url, warned):
    from orders.checks import check_site_url

    settings.SITE_URL = site_url

    assert [message.id for message in check_site_url(None)] == (["orders.W001"] if warned else [])
