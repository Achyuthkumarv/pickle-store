import re
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages

from cart.models import Cart, CartItem, Coupon
from cart.tests.factories import add, make_coupon
from core.models import SiteConfig
from orders.models import Order

from .factories import CHECKOUT_DATA

pytestmark = pytest.mark.django_db

CHECKOUT = "/checkout/"


def messages_of(response):
    return [(m.level_tag, str(m)) for m in get_messages(response.wsgi_request)]


def page_keys(client):
    """{method: key} of the totals the checkout page shows (its checkout_key_<method> inputs)."""
    content = client.get(CHECKOUT).content.decode()
    return dict(re.findall(r'name="checkout_key_(\w+)" value="([0-9a-f]+)"', content))


def post_checkout(client, payment_method="cod", keys=None, **fields):
    keys = page_keys(client) if keys is None else keys
    data = {
        **CHECKOUT_DATA,
        "payment_method": payment_method,
        **{f"checkout_key_{method}": key for method, key in keys.items()},
        **fields,
    }
    return client.post(CHECKOUT, {k: v for k, v in data.items() if v is not None})


def jars_in_cart():
    return {
        item.variant.size_label: item.quantity
        for item in CartItem.objects.select_related("variant")
    }


# ---------- Getting in ----------


def test_an_empty_cart_goes_back_to_the_cart(client, config):
    response = client.get(CHECKOUT)

    assert response.status_code == 302 and response["Location"] == "/cart/"
    assert messages_of(response) == [
        ("info", "Your cart is empty. Add a pickle or two before checking out.")
    ]


def test_a_cart_with_a_problem_goes_back_to_the_cart(client, config, small):
    add(client, small, 2)
    small.stock = 1
    small.save()

    response = client.get(CHECKOUT)

    assert response["Location"] == "/cart/"
    assert messages_of(response)[-1] == (
        "error",
        "Some items in your cart need your attention before you can check out.",
    )


def test_buy_now_opens_checkout(client, config, small):
    response = add(client, small, 1, buy_now="1", follow=True)

    assert response.redirect_chain == [(CHECKOUT, 302)]
    assert response.status_code == 200
    assert "<h1>Checkout</h1>" in response.content.decode()


def test_the_cart_page_links_to_checkout(client, config, small):
    add(client, small, 1)

    content = client.get("/cart/").content.decode()

    assert '<a class="btn btn-primary btn-lg btn-block" href="/checkout/">' in content


# ---------- The page ----------


def test_page_shows_the_order_and_both_payment_methods(client, config, small, large):
    add(client, small, 2)
    add(client, large, 1)

    response = client.get(CHECKOUT)

    assert response.status_code == 200
    content = response.content.decode()
    # Numbered steps, the lines with their photos' slots, and totals for each payment method.
    for number, step in enumerate(("Contact", "Delivery address", "Payment"), start=1):
        assert f'<span class="step-num" aria-hidden="true">{number}</span>{step}</h2>' in content
    assert content.count('class="checkout-item"') == 2
    assert 'data-totals-for="razorpay">' in content  # shown: the default method
    assert 'data-totals-for="cod" hidden>' in content
    assert "Pay online" in content and "UPI, cards, net banking via Razorpay" in content
    assert "Cash on Delivery" in content and "+₹40 COD charge" in content
    assert 'data-total="₹1,097"' in content and 'data-total="₹1,137"' in content
    assert "Continue to payment · ₹1,097" in content
    assert 'data-button="Place order · ₹1,137"' in content
    assert '<span class="checkout-summary-toggle-total" data-summary-total>₹1,097</span>' in content
    assert "Usually delivered within 3–5 working days." in content
    assert response.context["quote"].totals["cod"].cod_charge == Decimal("40.00")


def test_only_online_payment_while_cod_is_off(client, config, small):
    config.cod_enabled = False
    config.save()
    add(client, small, 1)

    content = client.get(CHECKOUT).content.decode()

    assert 'value="razorpay"' in content
    assert "Cash on Delivery" not in content and 'value="cod"' not in content


def test_signed_in_customers_get_their_details_filled_in(client, config, small, customer):
    client.force_login(customer)
    add(client, small, 1)

    form = client.get(CHECKOUT).context["form"]

    assert form["full_name"].value() == "Meena Iyer"
    assert form["email"].value() == "meena@example.com"
    assert form["phone"].value() == "+91 91234 56789"


def test_checkout_pages_are_private(client, config, small):
    add(client, small, 1)

    response = client.get(CHECKOUT)

    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    assert '<meta name="robots" content="noindex">' in response.content.decode()


def test_trust_line_shows_the_fssai_number_when_set(client, config, small):
    add(client, small, 1)
    assert "FSSAI" not in client.get(CHECKOUT).content.decode()
    config.fssai_number = "12345678901234"
    config.save()

    assert "FSSAI Lic. No. 12345678901234" in client.get(CHECKOUT).content.decode()


# ---------- Placing orders ----------


def test_cod_order_is_placed_and_the_customer_sees_it(
    client, config, small, mailoutbox, django_capture_on_commit_callbacks
):
    add(client, small, 2)

    with django_capture_on_commit_callbacks(execute=True):
        response = post_checkout(client, "cod", phone="+91 98765-43210", email="Asha@Example.com")

    order = Order.objects.get()
    assert response.status_code == 302
    assert response["Location"] == f"{order.get_absolute_url()}?placed=1"
    assert (order.status, order.payment_status, order.total) == (
        "confirmed",
        "cod_pending",
        Decimal("498.00"),  # 398 + 60 delivery + 40 COD
    )
    assert (order.phone, order.email) == ("9876543210", "asha@example.com")
    assert jars_in_cart() == {}
    small.refresh_from_db()
    assert small.stock == 8
    assert len(mailoutbox) == 2
    page = client.get(response["Location"])
    assert "Your order has been placed" in page.content.decode()
    assert page.context["cart_item_count"]() == 0


def test_online_order_goes_to_the_pay_page_with_the_cart_kept(
    client, config, small, mailoutbox, razorpay_api
):
    add(client, small, 2)

    response = post_checkout(client, "razorpay")

    order = Order.objects.get()
    assert response["Location"] == order.get_pay_url()
    assert (order.status, order.payment_status) == ("pending_payment", "pending")
    assert jars_in_cart() == {"250 g": 2}
    small.refresh_from_db()
    assert small.stock == 10
    page = client.get(response["Location"]).content.decode()
    assert "Pay ₹458" in page and 'id="rzp-options"' in page  # Razorpay Checkout (Phase 5)
    assert mailoutbox == []


def test_stock_running_out_before_the_click_goes_back_to_the_cart(client, config, small):
    add(client, small, 2)
    keys = page_keys(client)
    small.stock = 1
    small.save()

    response = post_checkout(client, "cod", keys=keys)

    assert response["Location"] == "/cart/"
    assert messages_of(response) == [
        ("error", "Some items in your cart need your attention before you can check out.")
    ]
    assert Order.objects.count() == 0


def test_stock_running_out_during_the_click_goes_back_to_the_cart(
    client, config, small, monkeypatch
):
    """The sizes are checked again once locked: stock sold between the page's check and the
    order's transaction still stops the order (OutOfStock)."""
    add(client, small, 2)
    keys = page_keys(client)
    small.stock = 1
    small.save()
    monkeypatch.setattr("orders.views.cart_issues", lambda cart, items=None: {})

    response = post_checkout(client, "cod", keys=keys)

    assert response["Location"] == "/cart/"
    assert messages_of(response) == [
        (
            "error",
            "Sorry, we only have 1 of Mango Pickle (250 g) left. "
            "Please update your cart to continue.",
        )
    ]
    assert Order.objects.count() == 0
    assert jars_in_cart() == {"250 g": 2}


def test_invalid_details_are_shown_again_with_messages(client, config, small):
    add(client, small, 1)

    response = post_checkout(client, "cod", phone="12345", pincode="0123", state="XX")

    assert response.status_code == 200
    content = response.content.decode()
    # The error summary links each message to its field; the fields show them too.
    assert "Please check these details:" in content
    for field, message in [
        ("phone", "Enter a 10-digit mobile number, for example 98765 43210."),
        ("pincode", "Enter a valid 6-digit PIN code."),
        ("state", "Please choose your state from the list."),
    ]:
        assert f'<li><a href="#id_{field}">{message}</a></li>' in content
        assert f'<p class="field-error">{message}</p>' in content
    assert 'value="Asha Rao"' in content  # what was typed is kept
    assert Order.objects.count() == 0


def test_a_closed_store_shows_checkout_switched_off_and_refuses_orders(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    config.is_store_open = False
    config.save()

    page = client.get(CHECKOUT).content.decode()
    response = post_checkout(client, "cod", keys=keys)

    assert page.count('<fieldset class="card checkout-step" disabled>') == 3  # all three steps
    assert "data-checkout-button disabled>" in page
    assert "Checkout is closed." in page
    assert response["Location"] == "/cart/"
    assert messages_of(response) == [
        (
            "error",
            "We're not taking new orders right now. Your cart is saved, so please check back soon.",
        )
    ]
    assert Order.objects.count() == 0


def test_nothing_to_pay_hides_the_payment_choice(client, config, small):
    config.free_shipping_threshold = Decimal("0.00")
    config.save()
    add(client, small, 1)
    cart = Cart.objects.get()
    cart.coupon = make_coupon("FREEJAR", value="100.00")
    cart.save()

    content = client.get(CHECKOUT).content.decode()
    response = post_checkout(client, payment_method=None)

    assert 'name="payment_method"' not in content
    assert "Nothing to pay: your coupon covers the whole order." in content
    assert ">Place order</span>" in content
    order = Order.objects.get()
    assert response["Location"] == f"{order.get_absolute_url()}?placed=1"
    assert (order.payment_method, order.payment_status, order.total) == ("none", "paid", 0)


def test_coupon_used_up_meanwhile_shows_the_new_total(client, config, small):
    coupon = make_coupon("LASTONE", value="10.00", usage_limit=1)
    add(client, small, 2)
    cart = Cart.objects.get()
    cart.coupon = coupon
    cart.save()
    keys = page_keys(client)
    Coupon.objects.filter(pk=coupon.pk).update(used_count=1)

    response = post_checkout(client, "cod", keys=keys)

    assert response.status_code == 200
    content = response.content.decode()
    assert (
        "Coupon LASTONE has reached its usage limit. Your total is now ₹498. "
        "Please check your order and place it again."
    ) in content
    assert 'value="Asha Rao"' in content
    assert response.context["quote"].keys["cod"] != keys["cod"]
    assert Order.objects.count() == 0
    # Placing it again at the new total works, without the coupon.
    order_response = post_checkout(client, "cod")
    order = Order.objects.get()
    assert order_response.status_code == 302 and order.coupon_code == ""


def test_a_price_change_since_the_page_was_shown_is_pointed_out(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    small.price = Decimal("249.00")
    small.save()

    response = post_checkout(client, "razorpay", keys=keys)

    assert response.status_code == 200
    assert (
        "Your cart or our prices changed since you opened checkout. Your total is now ₹309."
        in response.content.decode()
    )
    assert Order.objects.count() == 0


def test_a_post_without_the_page_key_is_not_placed(client, config, small):
    add(client, small, 1)

    response = post_checkout(client, "cod", keys={})

    assert response.status_code == 200
    assert "Please check your order and place it again." in response.content.decode()
    assert Order.objects.count() == 0


def test_a_second_click_lands_on_the_order_the_first_one_placed(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    first = post_checkout(client, "cod", keys=keys)

    second = post_checkout(client, "cod", keys=keys)

    order = Order.objects.get()
    assert first["Location"] == f"{order.get_absolute_url()}?placed=1"
    assert second["Location"] == order.get_absolute_url()
    assert messages_of(second) == [("info", f"Your order {order.number} has been placed.")]


def test_mail_problems_never_break_checkout(
    client, config, small, settings, django_capture_on_commit_callbacks, caplog
):
    settings.EMAIL_BACKEND = "core.tests.failing_email_backend.FailingBackend"
    add(client, small, 1)

    with django_capture_on_commit_callbacks(execute=True):
        response = post_checkout(client, "cod")

    order = Order.objects.get()
    assert response["Location"] == f"{order.get_absolute_url()}?placed=1"
    assert "Could not send the confirmation email" in caplog.text


def test_the_order_uses_the_store_settings_at_the_time(client, config, small):
    """SiteConfig is read once per request; a new request sees new settings."""
    add(client, small, 1)
    config.cod_charge = Decimal("25.00")
    config.save()

    response = post_checkout(client, "cod")

    assert response.status_code == 302
    assert Order.objects.get().cod_charge == SiteConfig.get().cod_charge == Decimal("25.00")


def test_a_form_with_mistakes_also_points_out_a_new_total(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    small.price = Decimal("249.00")
    small.save()

    response = post_checkout(client, "cod", keys=keys, pincode="12")

    content = response.content.decode()
    assert "Your total is now ₹349." in content  # 249 + 60 delivery + 40 COD
    assert "Enter a valid 6-digit PIN code." in content
    assert Order.objects.count() == 0


# ---------- Submitting an online checkout again (no second order for one payment) ----------


def test_double_submit_of_an_online_checkout_makes_one_order(client, config, small):
    add(client, small, 2)
    keys = page_keys(client)

    first = post_checkout(client, "razorpay", keys=keys)
    second = post_checkout(client, "razorpay", keys=keys)

    order = Order.objects.get()
    assert first["Location"] == second["Location"] == order.get_pay_url()
    assert order.status_logs.count() == 1


def test_back_and_submit_again_reuses_the_unpaid_order(client, config, small):
    add(client, small, 2)
    first = post_checkout(client, "razorpay")

    again = post_checkout(client, "razorpay")  # Back to checkout (a fresh page), submit again

    assert Order.objects.count() == 1
    assert again["Location"] == first["Location"]


def test_submitting_again_with_a_new_address_updates_the_same_order(client, config, small):
    add(client, small, 1)
    post_checkout(client, "razorpay")

    response = post_checkout(
        client, "razorpay", line1="House 7, Temple Street", city="Vijayawada", pincode="520001"
    )

    order = Order.objects.get()
    assert response["Location"] == order.get_pay_url()
    assert (order.line1, order.city, order.pincode) == (
        "House 7, Temple Street",
        "Vijayawada",
        "520001",
    )


def test_a_changed_cart_makes_a_new_order_and_leaves_the_old_one(client, config, small, medium):
    add(client, small, 1)
    post_checkout(client, "razorpay")
    add(client, medium, 1)

    response = post_checkout(client, "razorpay")

    old, new = Order.objects.order_by("pk")
    assert response["Location"] == new.get_pay_url()
    assert old.status == new.status == "pending_payment"
    assert new.subtotal == old.subtotal + medium.price


def test_a_failed_payment_attempt_is_reused_but_a_paid_order_is_not(client, config, small):
    from orders.services import mark_paid, mark_payment_failed

    add(client, small, 1)
    post_checkout(client, "razorpay")
    order = Order.objects.get()
    mark_payment_failed(order, "declined")

    post_checkout(client, "razorpay")
    assert Order.objects.count() == 1

    mark_paid(order, "pay_1", "checkout")  # clears the cart it came from
    add(client, small, 1)
    post_checkout(client, "razorpay")
    assert Order.objects.count() == 2


def test_cash_on_delivery_never_reuses_an_unpaid_online_order(client, config, small):
    add(client, small, 1)
    post_checkout(client, "razorpay")

    response = post_checkout(client, "cod")

    online, cod = Order.objects.order_by("pk")
    assert response["Location"] == f"{cod.get_absolute_url()}?placed=1"
    assert (online.status, cod.status) == ("pending_payment", "confirmed")


# ---------- One key per payment method ----------


def test_a_cod_charge_change_does_not_stop_someone_paying_online(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    config.cod_charge = Decimal("50.00")
    config.save()

    response = post_checkout(client, "razorpay", keys=keys)

    assert response.status_code == 302
    assert Order.objects.get().payment_method == "razorpay"


def test_a_cod_charge_change_is_pointed_out_to_cod_payers(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    config.cod_charge = Decimal("50.00")
    config.save()

    response = post_checkout(client, "cod", keys=keys)

    assert response.status_code == 200
    assert "Your total is now ₹309." in response.content.decode()  # 199 + 60 + 50
    assert Order.objects.count() == 0


def test_cod_switched_off_while_the_page_was_open(client, config, small):
    add(client, small, 1)
    keys = page_keys(client)
    config.cod_enabled = False
    config.save()

    response = post_checkout(client, "cod", keys=keys)

    content = response.content.decode()
    assert (
        "Cash on Delivery is no longer available. Please choose another payment method." in content
    )
    assert "prices changed" not in content
    assert Order.objects.count() == 0


def test_contact_and_address_are_fieldsets_with_legends(client, config, small):
    add(client, small, 1)

    content = client.get(CHECKOUT).content.decode()

    for number, step in enumerate(("Contact", "Delivery address", "Payment"), start=1):
        assert (
            '<fieldset class="card checkout-step">\n            <legend><h2 class="checkout-step-'
            f'title"><span class="step-num" aria-hidden="true">{number}</span>{step}</h2></legend>'
        ) in content
    assert "<fieldset" in content and content.count("<fieldset") == content.count("<legend")


def test_nothing_to_pay_has_no_razorpay_line(client, config, small):
    config.free_shipping_threshold = Decimal("0.00")
    config.save()
    add(client, small, 1)
    cart = Cart.objects.get()
    cart.coupon = make_coupon("FREEJAR", value="100.00")
    cart.save()

    content = client.get(CHECKOUT).content.decode()

    assert "Razorpay" not in content
