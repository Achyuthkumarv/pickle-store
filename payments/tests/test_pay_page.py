import json
import re

import pytest
import requests
from django.conf import settings
from razorpay.errors import BadRequestError, ServerError

from cart.tests.factories import add
from orders.models import Order, OrderStatus, PaymentStatus
from orders.services import mark_paid, mark_payment_failed, transition
from orders.tests.factories import CHECKOUT_DATA, order_for
from payments.services import PaymentGatewayError, ensure_razorpay_order

from .factories import VERIFY_URL

pytestmark = pytest.mark.django_db


def options_of(content):
    """The Checkout.js options the page hands pay.js (json_script)."""
    found = re.search(r'<script id="rzp-options" type="application/json">(.*?)</script>', content)
    assert found, "no Checkout options on the page"
    return json.loads(found.group(1))


# ---------- The Razorpay order ----------


def test_ensure_razorpay_order_creates_once(config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")

    first = ensure_razorpay_order(order)
    second = ensure_razorpay_order(Order.objects.get(pk=order.pk))

    assert first == second == "order_Test0000000001"
    razorpay_api.order.create.assert_called_once_with(
        {
            "amount": 25900,  # ₹199 + ₹60 delivery, in paise
            "currency": "INR",
            "receipt": order.number,
            "notes": {"order_number": order.number, "email": "asha@example.com"},
        }
    )
    order.refresh_from_db()
    assert order.razorpay_order_id == "order_Test0000000001"


def test_a_stale_copy_of_the_order_does_not_create_a_second_razorpay_order(
    config, small, razorpay_api
):
    order = order_for([(small, 1)], payment_method="razorpay")
    stale = Order.objects.get(pk=order.pk)  # loaded before the first pay page saved its id

    ensure_razorpay_order(order)

    assert ensure_razorpay_order(stale) == order.razorpay_order_id
    assert razorpay_api.order.create.call_count == 1


def test_duplicate_receipt_reuses_the_razorpay_order_already_made(config, small, razorpay_api):
    """Razorpay documents a second order with the same receipt as refused ("Duplicate request").
    Then the unpaid order for the same amount is looked up by receipt and reused."""
    order = order_for([(small, 1)], payment_method="razorpay")
    used = order_for([(small, 1)], payment_method="razorpay")
    used.razorpay_order_id = "order_UsedElsewhere01"
    used.save(update_fields=["razorpay_order_id"])
    razorpay_api.order.create.side_effect = BadRequestError(
        "Duplicate request. This request has already been processed."
    )

    def found(receipt, id, amount=25900, status="created", created_at=1758789990):
        return {
            "id": id,
            "entity": "order",
            "amount": amount,
            "currency": "INR",
            "receipt": receipt,
            "status": status,
            "created_at": created_at,
        }

    razorpay_api.order.all.return_value = {
        "entity": "collection",
        "count": 5,
        "items": [
            found(order.number, "order_AlreadyPaid0001", status="paid", created_at=1758789999),
            found(order.number, "order_OtherAmount0001", amount=19900, created_at=1758789998),
            found(order.number, "order_UsedElsewhere01", created_at=1758789997),
            found("PKL-99999", "order_OtherReceipt01", created_at=1758789996),
            found(order.number, "order_Reusable000001", status="attempted"),
        ],
    }

    assert ensure_razorpay_order(order) == "order_Reusable000001"
    razorpay_api.order.all.assert_called_once_with({"receipt": order.number})
    order.refresh_from_db()
    assert order.razorpay_order_id == "order_Reusable000001"


def test_duplicate_receipt_with_nothing_to_reuse_is_a_gateway_error(config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")
    razorpay_api.order.create.side_effect = BadRequestError(
        "Duplicate request. This request has already been processed."
    )
    razorpay_api.order.all.return_value = {"entity": "collection", "count": 0, "items": []}

    with pytest.raises(PaymentGatewayError, match="none can be reused"):
        ensure_razorpay_order(order)

    order.refresh_from_db()
    assert order.razorpay_order_id == ""


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectionError("no route to host"),
        requests.exceptions.ReadTimeout("read timed out"),
        ServerError("The server encountered an error."),
        BadRequestError("The amount must be at least INR 1.00."),
    ],
)
def test_razorpay_errors_become_gateway_errors(config, small, razorpay_api, error):
    order = order_for([(small, 1)], payment_method="razorpay")
    razorpay_api.order.create.side_effect = error

    with pytest.raises(PaymentGatewayError):
        ensure_razorpay_order(order)

    razorpay_api.order.all.assert_not_called()
    order.refresh_from_db()
    assert order.razorpay_order_id == ""


@pytest.mark.parametrize(
    "reply",
    [
        {"id": "order_Test0000000001", "amount": 100, "status": "created"},  # another amount
        {"error": {"code": "BAD_REQUEST_ERROR"}},  # no id
        "not json",
    ],
)
def test_an_unexpected_reply_is_a_gateway_error(config, small, razorpay_api, reply):
    order = order_for([(small, 1)], payment_method="razorpay")
    razorpay_api.order.create.side_effect = None
    razorpay_api.order.create.return_value = reply

    with pytest.raises(PaymentGatewayError):
        ensure_razorpay_order(order)

    order.refresh_from_db()
    assert order.razorpay_order_id == ""


def test_no_keys_no_call(config, small, razorpay_api, settings):
    settings.RAZORPAY_KEY_SECRET = ""
    order = order_for([(small, 1)], payment_method="razorpay")

    with pytest.raises(PaymentGatewayError, match="not set up"):
        ensure_razorpay_order(order)

    razorpay_api.order.create.assert_not_called()


# ---------- The page ----------


def test_pay_page_opens_razorpay_checkout(client, config, small, large, razorpay_api):
    order = order_for([(small, 2), (large, 1)], payment_method="razorpay")

    response = client.get(order.get_pay_url())

    assert response.status_code == 200
    assert [t.name for t in response.templates][0] == "orders/pay.html"
    content = response.content.decode()
    order.refresh_from_db()
    assert options_of(content) == {
        "key": settings.RAZORPAY_KEY_ID,
        "amount": 109700,  # ₹1,097, free delivery from ₹999
        "currency": "INR",
        "name": "Amma's Pickles",
        "description": f"Order {order.number}",
        "order_id": order.razorpay_order_id,
        "prefill": {"name": "Asha Rao", "email": "asha@example.com", "contact": "+919876543210"},
        "notes": {"order_number": order.number},
        "theme": {"color": "#3F6B2F"},
        "image": "http://testserver/static/img/brand-mark-256.png",
    }
    assert '<script src="https://checkout.razorpay.com/v1/checkout.js" defer></script>' in content
    assert "js/pay.js" in content
    # The handler's form: CSRF-protected, posting to the verify endpoint.
    form = re.search(
        r'<form method="post" action="([^"]+)" data-verify-form hidden>(.*?)</form>', content, re.S
    )
    assert form and form.group(1) == VERIFY_URL
    assert 'name="csrfmiddlewaretoken"' in form.group(2)
    for name in ("razorpay_order_id", "razorpay_payment_id", "razorpay_signature"):
        assert f'<input type="hidden" name="{name}">' in form.group(2)
    # What the customer sees.
    assert "Complete your payment" in content and f"Order {order.number}" in content
    assert "Pay ₹1,097" in content and "data-auto-open" in content
    assert "UPI &middot; Cards &middot; Net banking &middot; Wallets" in content
    assert "Secure payment by Razorpay. We never see your card or UPI details." in content
    assert "JavaScript is needed to pay online." in content  # inside <noscript>
    assert "Mango Pickle" in content and "250 g &middot; 2 &times; ₹199" in content
    assert ">₹1,097</dd>" in content  # the amounts include
    assert "Hyderabad, Telangana 500034" in content and "+91 98765 43210" in content
    assert 'Wrong address? <a href="/checkout/">Go back to checkout</a>' in content
    assert f"Mention <strong>{order.number}</strong>" in content
    # Checkout's bank popup (card and net banking authentication) must stay linked to the page.
    assert response["Cross-Origin-Opener-Policy"] == "same-origin-allow-popups"
    assert client.get("/")["Cross-Origin-Opener-Policy"] == "same-origin"  # elsewhere unchanged
    # Private, like every order page.
    assert "no-store" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    assert '<meta name="robots" content="noindex">' in content
    assert 'class="wa-float"' not in content


def test_pay_page_hides_secret(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")

    content = client.get(order.get_pay_url()).content.decode()

    assert settings.RAZORPAY_KEY_ID in content  # the public key id is needed by Checkout.js
    assert settings.RAZORPAY_KEY_SECRET not in content
    assert settings.RAZORPAY_WEBHOOK_SECRET not in content


def test_pay_page_reuses_its_razorpay_order(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")

    first = options_of(client.get(order.get_pay_url()).content.decode())
    again = options_of(client.get(order.get_pay_url()).content.decode())

    assert first["order_id"] == again["order_id"] == "order_Test0000000001"
    assert razorpay_api.order.create.call_count == 1


def test_a_failed_attempt_can_be_paid_again_on_the_same_razorpay_order(
    client, config, small, razorpay_api
):
    order = order_for([(small, 1)], payment_method="razorpay")
    client.get(order.get_pay_url())
    mark_payment_failed(order, "Payment was unsuccessful (pay_Failed000000001)")

    response = client.get(order.get_pay_url())

    assert response.status_code == 200
    assert options_of(response.content.decode())["order_id"] == "order_Test0000000001"
    assert razorpay_api.order.create.call_count == 1


def test_pay_page_says_so_when_razorpay_is_unreachable(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")
    razorpay_api.order.create.side_effect = requests.exceptions.ConnectTimeout("timed out")

    response = client.get(order.get_pay_url())

    assert response.status_code == 503
    content = response.content.decode()
    assert "We couldn't start the payment" in content
    assert "nothing has been charged" in content
    assert (
        f'<a class="btn btn-primary btn-lg btn-block" href="{order.get_pay_url()}">Try again</a>'
        in content
    )
    assert "checkout.razorpay.com" not in content and "rzp-options" not in content
    assert "data-verify-form" not in content
    assert "Mango Pickle" in content  # the order summary is still there
    assert "no-store" in response["Cache-Control"]
    # Trying again once Razorpay answers opens Checkout.
    razorpay_api.order.create.side_effect = None
    razorpay_api.order.create.return_value = {"id": "order_Test0000000009", "amount": 25900}

    again = client.get(order.get_pay_url())

    assert again.status_code == 200
    assert options_of(again.content.decode())["order_id"] == "order_Test0000000009"


def test_pay_page_without_razorpay_keys(client, config, small, razorpay_api, settings):
    settings.RAZORPAY_KEY_ID = ""
    order = order_for([(small, 1)], payment_method="razorpay")

    response = client.get(order.get_pay_url())

    assert response.status_code == 503
    assert "We couldn't start the payment" in response.content.decode()
    razorpay_api.order.create.assert_not_called()


def test_pay_page_does_not_open_by_itself_after_an_error(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")
    client.get(order.get_pay_url())
    order.refresh_from_db()
    bad = {
        "razorpay_order_id": order.razorpay_order_id,
        "razorpay_payment_id": "pay_Test0000000001",
        "razorpay_signature": "0" * 64,
    }

    response = client.post(VERIFY_URL, bad, follow=True)

    content = response.content.decode()
    assert response.redirect_chain == [(order.get_pay_url(), 302)]
    assert (
        "We couldn&#x27;t verify that payment. If money was deducted, it will be confirmed or "
        "refunded automatically — contact us before paying again."
    ) in content
    # Still payable, but the button steps back and Checkout doesn't open by itself.
    assert "data-auto-open" not in content
    assert 'class="btn btn-outline btn-lg btn-block pay-button"' in content
    # The next visit is back to normal.
    again = client.get(order.get_pay_url()).content.decode()
    assert (
        "data-auto-open" in again and 'class="btn btn-primary btn-lg btn-block pay-button"' in again
    )


@pytest.mark.parametrize("state", ["paid", "cancelled", "cod"])
def test_orders_not_waiting_for_an_online_payment_go_to_their_page(
    client, config, small, razorpay_api, state
):
    order = order_for([(small, 1)], payment_method="cod" if state == "cod" else "razorpay")
    if state == "paid":
        mark_paid(order, "pay_Test0000000001", "checkout")
    elif state == "cancelled":
        transition(order, OrderStatus.CANCELLED)

    response = client.get(order.get_pay_url())

    assert response.status_code == 302 and response["Location"] == order.get_absolute_url()
    razorpay_api.order.create.assert_not_called()


def test_pay_page_is_get_only(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")

    assert client.post(order.get_pay_url()).status_code == 405
    razorpay_api.order.create.assert_not_called()


# ---------- Getting there ----------


def test_continue_to_payment_lands_on_the_pay_page(client, config, small, razorpay_api):
    add(client, small, 2)
    page = client.get("/checkout/").content.decode()
    key = re.search(r'name="checkout_key_razorpay" value="([0-9a-f]+)"', page).group(1)

    response = client.post(
        "/checkout/",
        {**CHECKOUT_DATA, "payment_method": "razorpay", "checkout_key_razorpay": key},
        follow=True,
    )

    order = Order.objects.get()
    assert response.redirect_chain == [(order.get_pay_url(), 302)]
    assert options_of(response.content.decode())["amount"] == 45800
    assert order.payment_status == PaymentStatus.PENDING


def test_complete_payment_on_the_order_page_opens_the_pay_page(client, config, small, razorpay_api):
    order = order_for([(small, 1)], payment_method="razorpay")
    order_page = client.get(order.get_absolute_url()).content.decode()

    assert f'href="{order.get_pay_url()}"' in order_page and "Complete payment" in order_page
    assert client.get(order.get_pay_url()).status_code == 200


# ---------- Queries ----------


def test_pay_page_queries_do_not_grow_with_the_items(client, config, small, medium, razorpay_api):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from catalog.tests.factories import make_image, make_product

    def count(order):
        client.get(order.get_pay_url())  # the first visit creates the Razorpay order
        with CaptureQueriesContext(connection) as queries:
            assert client.get(order.get_pay_url()).status_code == 200
        return len(queries)

    make_image(small.product)
    few = count(order_for([(small, 1)], payment_method="razorpay"))
    lines = [(small, 1), (medium, 1)]
    for number in range(3):
        extra = make_product(f"Pickle {number}")
        make_image(extra)
        lines.append((extra.variants.get(), 1))

    many = count(order_for(lines, payment_method="razorpay"))

    assert many == few
    assert many <= 8


def test_checkout_shows_the_store_logo_when_there_is_one(client, config, small, razorpay_api):
    from catalog.tests.factories import image_upload

    config.logo = image_upload("logo.png", size=(300, 300), fmt="PNG")
    config.save()
    order = order_for([(small, 1)], payment_method="razorpay")

    options = options_of(client.get(order.get_pay_url()).content.decode())

    assert options["image"] == f"http://testserver{config.logo.url}"
    assert options["image"].startswith("http://testserver/media/site/")
