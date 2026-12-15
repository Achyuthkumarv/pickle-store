import uuid

import pytest

from orders.models import OrderStatus, PaymentMethod, PaymentStatus
from orders.services import mark_payment_failed, transition

from .factories import make_order, order_for

pytestmark = pytest.mark.django_db


def page(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.status_code
    return response.content.decode()


# ---------- Order page ----------


def test_the_order_page_needs_the_right_token(client, config, small):
    order = order_for([(small, 1)])

    assert client.get(order.get_absolute_url()).status_code == 200
    assert client.get(f"/orders/{order.number}/{uuid.uuid4()}/").status_code == 404
    assert client.get(f"/orders/PKL-99999/{order.access_token}/").status_code == 404
    assert client.get(f"/orders/{order.number}/not-a-token/").status_code == 404


def test_order_page_is_private(client, config, small):
    response = client.get(order_for([(small, 1)]).get_absolute_url())

    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    assert '<meta name="robots" content="noindex">' in response.content.decode()


def test_placed_banner_for_a_new_cod_order(client, config, small):
    order = order_for([(small, 2)])

    content = page(client, f"{order.get_absolute_url()}?placed=1")

    assert "Thank you, Asha!" in content
    assert "Your order has been placed" in content
    assert "Please keep <strong>₹498</strong> ready." in content
    assert "Your order has been placed" not in page(client, order.get_absolute_url())


def test_order_page_shows_items_amounts_address_and_payment(client, config, small, large):
    order = order_for([(small, 2), (large, 1)], line2="Road No. 12", customer_note="Ring twice")

    content = page(client, order.get_absolute_url())

    assert f"Order {order.number}" in content
    assert "Mango Pickle" in content and "250 g &middot; 2 &times; ₹199" in content
    assert "₹398" in content and "₹699" in content
    assert "Hyderabad, Telangana 500034" in content and "+91 98765 43210" in content
    assert "Road No. 12" in content and "Ring twice" in content
    assert "Cash on Delivery · pay when your order arrives" in content
    assert ">₹1,137</dd>" in content  # 1097 + free delivery + 40 COD
    assert "Usually delivered within 3–5 working days." in content
    assert order.get_invoice_url() in content


def test_timeline_marks_the_current_step(client, config, small):
    order = order_for([(small, 1)])

    content = page(client, order.get_absolute_url())

    assert '<li class="timeline-step is-current" aria-current="step">' in content
    assert content.count("timeline-step is-upcoming") == 3
    transition(order, OrderStatus.SHIPPED)
    order.tracking_courier, order.tracking_number = "DTDC", "D1234567"
    order.save(update_fields=["tracking_courier", "tracking_number"])

    content = page(client, order.get_absolute_url())

    assert content.count("timeline-step is-done") == 2  # confirmed, and processing (skipped)
    assert content.count("timeline-step is-upcoming") == 1
    assert "DTDC &middot; Tracking number <strong>D1234567</strong>" in content
    assert "Usually delivered" not in content


def test_pending_online_order_offers_to_complete_payment(client, config, small):
    order = order_for([(small, 1)], payment_method="razorpay")

    content = page(client, f"{order.get_absolute_url()}?placed=1")

    assert "Waiting for your payment" in content
    assert "Your order has been placed" not in content  # not until it is paid
    assert f'href="{order.get_pay_url()}"' in content and "Complete payment" in content
    assert "timeline-step" not in content
    assert order.get_invoice_url() not in content
    mark_payment_failed(order, "declined")
    assert "Your last payment attempt didn't go through." in page(client, order.get_absolute_url())


def test_cancelled_order_is_shown_as_cancelled(client, config, small):
    order = order_for([(small, 1)])
    transition(order, OrderStatus.CANCELLED)

    content = page(client, order.get_absolute_url())

    assert "This order was cancelled" in content and "status-chip is-cancelled" in content
    assert "timeline-step" not in content


def test_whatsapp_help_link_only_when_a_number_is_set(client, config, small):
    order = order_for([(small, 1)])
    assert "wa.me" not in page(client, order.get_absolute_url())

    config.whatsapp_number = "+91 98480 22338"
    config.save()
    content = page(client, order.get_absolute_url())

    assert (
        "https://wa.me/919848022338?text=Hi%21%20I%20have%20a%20question%20about%20my%20order%20"
        f"{order.number}."
    ) in content


# ---------- Pay page ----------


def test_pay_page_opens_razorpay_checkout(client, config, small, razorpay_api):
    """The page itself is tested in payments/tests/test_pay_page.py."""
    order = order_for([(small, 1)], payment_method="razorpay")

    response = client.get(order.get_pay_url())

    assert response.status_code == 200
    assert response.context["order"] == order
    content = response.content.decode()
    assert "Pay ₹259" in content  # 199 + 60 delivery
    assert 'src="https://checkout.razorpay.com/v1/checkout.js"' in content
    assert "no-store" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"


def test_pay_page_sends_other_orders_to_their_page(client, config, small):
    cod = order_for([(small, 1)])
    paid = make_order(
        [(small, 1)], payment_method=PaymentMethod.RAZORPAY, payment_status=PaymentStatus.PAID
    )

    assert client.get(cod.get_pay_url())["Location"] == cod.get_absolute_url()
    assert client.get(paid.get_pay_url())["Location"] == paid.get_absolute_url()
    assert client.get(f"/checkout/pay/{cod.number}/{uuid.uuid4()}/").status_code == 404


# ---------- Tracking ----------


def test_track_page(client, config):
    content = page(client, "/track/")

    assert "Track your order" in content and 'name="number"' in content
    assert "csrfmiddlewaretoken" in content


@pytest.mark.parametrize(
    "number, phone",
    [
        (None, "9876543210"),
        (None, "+91 98765 43210"),
        ("lower", "098765 43210"),
    ],
)
def test_right_number_and_phone_open_the_order(client, config, small, number, phone):
    order = order_for([(small, 1)])
    typed = order.number.lower() if number == "lower" else order.number

    response = client.post("/track/", {"number": typed, "phone": phone})

    assert response.status_code == 302 and response["Location"] == order.get_absolute_url()


@pytest.mark.parametrize("which", ["phone", "number"])
def test_any_mismatch_gets_the_same_message(client, config, small, which):
    order = order_for([(small, 1)])
    data = {"number": order.number, "phone": "9876543210"}
    data[which] = "9123456789" if which == "phone" else "PKL-99999"

    response = client.post("/track/", data)

    assert response.status_code == 200
    content = response.content.decode()
    assert "We couldn&#x27;t find an order with those details." in content
    assert order.get_absolute_url() not in content


def test_footer_links_to_order_tracking(client, config):
    assert '<a href="/track/">Track your order</a>' in page(client, "/")


# ---------- Invoice ----------


def test_invoice(client, config, small):
    config.business_address = "12 Temple Street\nVijayawada 520001"
    config.phone = "+91 98480 22338"
    config.save()
    order = order_for([(small, 2)])

    response = client.get(order.get_invoice_url())

    assert response.status_code == 200
    content = response.content.decode()
    assert '<h1 class="invoice-title" id="invoice-title">Invoice</h1>' in content
    assert "Tax invoice" not in content and "Tax Invoice" not in content
    assert "Amma&#x27;s Pickles" in content and "12 Temple Street<br>Vijayawada 520001" in content
    assert "Phone: +91 98480 22338" in content and "Email: support@example.com" in content
    assert "FSSAI" not in content and "GSTIN" not in content
    assert "Hyderabad, Telangana 500034" in content
    assert "₹398" in content and "₹498" in content
    assert "Cash on Delivery · pay when your order arrives" in content
    assert "All prices are inclusive of applicable taxes." in content
    assert "no-store" in response["Cache-Control"]


def test_invoice_shows_fssai_and_gstin_when_set(client, config, small):
    config.fssai_number = "10019043002287"
    config.gstin = "36AAAAA0000A1Z5"
    config.save()
    order = order_for([(small, 1)])

    content = page(client, order.get_invoice_url())

    assert "FSSAI Lic. No. 10019043002287" in content
    assert "GSTIN 36AAAAA0000A1Z5" in content


def test_invoice_needs_the_right_token(client, config, small):
    order = order_for([(small, 1)])

    assert client.get(f"/orders/{order.number}/{uuid.uuid4()}/invoice/").status_code == 404


# ---------- Fix round ----------


def test_no_invoice_while_waiting_for_payment_or_once_cancelled(client, config, small):
    pending = order_for([(small, 1)], payment_method="razorpay")
    cancelled = order_for([(small, 1)])
    transition(cancelled, OrderStatus.CANCELLED)

    assert client.get(pending.get_invoice_url()).status_code == 404
    assert client.get(cancelled.get_invoice_url()).status_code == 404


def test_a_placed_link_to_a_cancelled_order_shows_no_thank_you(client, config, small):
    order = order_for([(small, 1)])
    transition(order, OrderStatus.CANCELLED)

    content = page(client, f"{order.get_absolute_url()}?placed=1")

    assert "Your order has been placed" not in content and "Thank you" not in content
    assert "This order was cancelled" in content


def test_a_placed_link_to_a_processing_order_still_thanks_the_customer(client, config, small):
    order = order_for([(small, 1)])
    transition(order, OrderStatus.PROCESSING)

    assert "Your order has been placed" in page(client, f"{order.get_absolute_url()}?placed=1")


def test_a_placed_link_to_an_unpaid_order_asks_for_the_payment(client, config, small):
    order = order_for([(small, 1)], payment_method="razorpay")

    content = page(client, f"{order.get_absolute_url()}?placed=1")

    assert "Complete your payment" in content and "Your order has been placed" not in content
    assert content.count(f'href="{order.get_pay_url()}"') == 1  # one button, in the banner


def test_order_pages_have_no_floating_whatsapp_button(client, config, small):
    config.whatsapp_number = "+91 98480 22338"
    config.save()
    order = order_for([(small, 2)])

    for url in (order.get_absolute_url(), order.get_invoice_url()):
        content = page(client, url)
        assert 'class="wa-float"' not in content and "has-wa-float" not in content
    assert 'class="wa-float"' in page(client, "/")
    assert "Chat on WhatsApp" in page(client, order.get_absolute_url())  # the page's own link


def test_devanagari_and_fullwidth_digits_find_the_order(client, config, small):
    order = order_for([(small, 1)])
    devanagari = order.number.translate(str.maketrans("0123456789", "०१२३४५६७८९"))

    response = client.post("/track/", {"number": devanagari, "phone": "९८७६५ ४३२१०"})
    fullwidth = client.post("/track/", {"number": order.number, "phone": "９８７６５４３２１０"})

    assert response["Location"] == fullwidth["Location"] == order.get_absolute_url()


# ---------- /track/ rate limit ----------


def test_track_allows_ten_lookups_per_visitor_then_says_wait(client, config, small):
    order = order_for([(small, 1)])
    wrong = {"number": order.number, "phone": "9123456789"}
    for _ in range(10):
        assert client.post("/track/", wrong).status_code == 200

    response = client.post("/track/", {"number": order.number, "phone": "9876543210"})

    assert response.status_code == 429
    content = response.content.decode()
    assert "Too many attempts, please try again in a few minutes." in content
    assert "Track your order" in content
    assert client.get("/track/").status_code == 200  # looking at the page isn't a lookup
    other = client.post(
        "/track/", {"number": order.number, "phone": "9876543210"}, REMOTE_ADDR="10.0.0.7"
    )
    assert other.status_code == 302  # another visitor is not held up


def test_behind_a_proxy_visitors_are_told_apart_by_x_forwarded_for(client, config, small, settings):
    settings.NUM_PROXIES = 1
    order = order_for([(small, 1)])
    wrong = {"number": order.number, "phone": "9123456789"}
    for _ in range(10):
        client.post("/track/", wrong, HTTP_X_FORWARDED_FOR="203.0.113.5")

    blocked = client.post("/track/", wrong, HTTP_X_FORWARDED_FOR="203.0.113.5")
    spoofed = client.post("/track/", wrong, HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.5")
    another = client.post("/track/", wrong, HTTP_X_FORWARDED_FOR="198.51.100.9")

    assert blocked.status_code == 429
    assert spoofed.status_code == 429  # a made-up address in front changes nothing
    assert another.status_code == 200
