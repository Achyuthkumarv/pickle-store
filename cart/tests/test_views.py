import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.contrib.sessions.models import Session
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cart.models import Cart, CartItem
from catalog.tests.factories import make_image

from .factories import add, make_cart, make_coupon

pytestmark = pytest.mark.django_db

CART = "/cart/"


def messages_of(response):
    """(level, extra tags, text) of the messages a redirect left for the next page."""
    return [(m.level_tag, m.extra_tags or "", str(m)) for m in get_messages(response.wsgi_request)]


def quantities():
    return {
        item.variant.size_label: item.quantity
        for item in CartItem.objects.select_related("variant")
    }


# ---------- Adding ----------


def test_guest_add_creates_a_cart_and_keeps_its_id_in_the_session(client, small):
    response = add(client, small, 2)

    assert response.status_code == 302
    assert response["Location"] == CART
    cart = Cart.objects.get()
    assert cart.user is None
    assert client.session["cart_id"] == cart.pk
    assert quantities() == {"250 g": 2}
    assert messages_of(response) == [
        ("success", "", "Added 2 × Mango Pickle (250 g) to your cart.")
    ]


def test_adding_the_same_size_again_increments_it(client, small):
    add(client, small, 1)
    add(client, small, 3)

    assert CartItem.objects.count() == 1
    assert quantities() == {"250 g": 4}
    assert Cart.objects.count() == 1


def test_quantity_is_capped_at_the_stock_with_a_message(client, large):
    response = add(client, large, 5)

    assert quantities() == {"1 kg": 3}
    assert messages_of(response) == [
        ("warning", "", "We only have 3 of Mango Pickle (1 kg) in stock, so your cart has 3.")
    ]


def test_product_page_add_shows_the_cart(client, medium):
    response = add(client, medium, 1, follow=True)

    assert response.redirect_chain == [(CART, 302)]
    content = response.content.decode()
    assert "Added Mango Pickle (500 g) to your cart." in content
    assert (
        '<h3 class="cart-line-title"><a href="/shop/mango-pickle/">Mango Pickle</a></h3>' in content
    )


def test_buy_now_goes_to_the_cart_until_checkout_exists(client, small, settings):
    settings.ROOT_URLCONF = "cart.tests.urls_without_checkout"

    response = add(client, small, 1, buy_now="1")

    assert response["Location"] == CART
    assert quantities() == {"250 g": 1}


def test_buy_now_goes_to_checkout_once_it_exists(client, small, settings):
    settings.ROOT_URLCONF = "cart.tests.urls_with_checkout"

    response = add(client, small, 2, buy_now="1")

    assert response["Location"] == "/checkout/"
    assert quantities() == {"250 g": 2}


def test_card_add_goes_back_to_the_card_with_a_view_cart_link(client, small):
    card = f"product-{small.product_id}"

    response = add(client, small, 1, next=f"/shop/?sort=price_asc#{card}")

    assert response["Location"] == f"/shop/?sort=price_asc#{card}"  # the fragment survives
    assert messages_of(response) == [
        ("success", f"view-cart at-{card}", "Added Mango Pickle (250 g) to your cart.")
    ]
    page = client.get("/shop/?sort=price_asc").content.decode()
    assert (
        f'<li class="success" data-target="{card}"><span>Added Mango Pickle (250 g) to your '
        'cart.</span><a class="message-link" href="/cart/">View cart</a></li>'
    ) in page
    assert f'<article class="product-card" id="{card}">' in page


@pytest.mark.parametrize(
    "next_url",
    [
        "https://evil.example/",
        "//evil.example/x",
        "/\\evil.example",
        "javascript:alert(1)",
        "shop/",
        "/shop/\nSet-Cookie: x=1",
        "/shop/\x00",
    ],
)
def test_unsafe_next_is_ignored(client, small, next_url):
    response = add(client, small, 1, next=next_url)

    assert response["Location"] == CART
    assert messages_of(response)[0][1] == ""  # no "View cart" link on the cart page itself


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"variant_id": "abc", "quantity": 1}, "Sorry, that size isn't available."),
        ({"variant_id": 999999, "quantity": 1}, "Sorry, that size isn't available."),
        ({"variant_id": "9" * 40, "quantity": 1}, "Sorry, that size isn't available."),
        ({"quantity": 1}, "Sorry, that size isn't available."),
        ({"variant_id": "VARIANT", "quantity": 0}, "Please choose a quantity of 1 or more."),
        ({"variant_id": "VARIANT", "quantity": "-2"}, "Please choose a quantity of 1 or more."),
        ({"variant_id": "VARIANT", "quantity": "two"}, "Please choose a quantity of 1 or more."),
        (
            {"variant_id": "VARIANT", "quantity": "9" * 5000},
            "Please choose a quantity of 1 or more.",
        ),
        ({"variant_id": "VARIANT\x00", "quantity": 1}, "Sorry, that size isn't available."),
    ],
)
def test_bad_input_is_refused_without_creating_a_cart(client, small, data, message):
    data = {key: str(value).replace("VARIANT", str(small.pk)) for key, value in data.items()}

    response = client.post("/cart/add/", data)

    assert response.status_code == 302
    level, _tags, text = messages_of(response)[0]
    assert level == "error" and text.startswith(message)
    assert Cart.objects.count() == 0
    assert "cart_id" not in client.session


def test_bad_input_from_the_product_page_goes_back_to_it(client, small):
    response = client.post("/cart/add/", {"variant_id": small.pk, "quantity": 0})

    assert response["Location"] == "/shop/mango-pickle/"


def test_sold_out_size_is_refused(client, small):
    small.stock = 0
    small.save()

    response = add(client, small, 1)

    assert response["Location"] == "/shop/mango-pickle/"
    assert messages_of(response) == [
        ("error", "", "Sorry, Mango Pickle (250 g) is sold out right now.")
    ]
    assert Cart.objects.count() == 0


@pytest.mark.parametrize("switch_off", ["variant", "product", "category"])
def test_sizes_that_are_switched_off_are_refused(client, small, switch_off):
    target = {
        "variant": small,
        "product": small.product,
        "category": small.product.category,
    }[switch_off]
    target.is_active = False
    target.save()

    response = add(client, small, 1, next="/")

    assert response["Location"] == "/"
    assert messages_of(response)[0][2] == "Sorry, Mango Pickle (250 g) is no longer available."
    assert Cart.objects.count() == 0


def test_hidden_products_send_the_customer_back_to_the_shop(client, small):
    small.product.is_active = False
    small.product.save()

    assert add(client, small, 1)["Location"] == "/shop/"


# ---------- Changing and removing lines ----------


def test_update_sets_the_quantity_and_returns_to_the_line(client, small):
    add(client, small, 2)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": 5})

    assert response["Location"] == f"/cart/#line-{item.pk}"
    assert quantities() == {"250 g": 5}


def test_update_is_capped_at_the_stock(client, large):
    add(client, large, 1)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": 9})

    assert quantities() == {"1 kg": 3}
    assert messages_of(response)[-1][0] == "warning"


def test_update_to_zero_removes_the_line(client, small):
    add(client, small, 2)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": 0})

    assert response["Location"] == CART
    assert not CartItem.objects.exists()
    assert messages_of(response)[-1] == (
        "success",
        "",
        "Removed Mango Pickle (250 g) from your cart.",
    )


@pytest.mark.parametrize("quantity", ["", "-1", "lots"])
def test_update_rejects_bad_quantities(client, small, quantity):
    add(client, small, 2)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": quantity})

    assert messages_of(response)[-1][0] == "error"
    assert quantities() == {"250 g": 2}


def test_remove(client, small, medium):
    add(client, small, 1)
    add(client, medium, 1)
    item = CartItem.objects.get(variant=small)

    response = client.post(f"/cart/remove/{item.pk}/")

    assert response["Location"] == CART
    assert quantities() == {"500 g": 1}
    assert messages_of(response)[-1][2] == "Removed Mango Pickle (250 g) from your cart."


def test_lines_of_another_cart_are_404(client, small, medium):
    other = make_cart(lines=[(small, 1)]).items.get()

    # Without a cart of one's own ...
    assert client.post(f"/cart/update/{other.pk}/", {"quantity": 3}).status_code == 404
    assert client.post(f"/cart/remove/{other.pk}/").status_code == 404
    # ... and with one.
    add(client, medium, 1)
    assert client.post(f"/cart/update/{other.pk}/", {"quantity": 3}).status_code == 404
    assert client.post(f"/cart/remove/{other.pk}/").status_code == 404
    assert client.post(f"/cart/remove/{2**64}/").status_code == 404  # beyond bigint: no crash
    other.refresh_from_db()
    assert other.quantity == 1


@pytest.mark.parametrize(
    "url",
    ["/cart/add/", "/cart/update/1/", "/cart/remove/1/", "/cart/coupon/", "/cart/coupon/remove/"],
)
def test_changes_need_post(client, url):
    assert client.get(url).status_code == 405


def test_the_cart_page_only_answers_get_and_head(client):
    assert client.head(CART).status_code == 200
    assert client.post(CART).status_code == 405


# ---------- Browsing leaves no trace ----------


def test_browsing_creates_no_cart_and_no_session(client, mango):
    for url in ("/", "/shop/", "/shop/mango-pickle/", CART):
        assert client.get(url).status_code == 200

    assert Cart.objects.count() == 0
    assert Session.objects.count() == 0


# ---------- Coupons ----------


def test_apply_and_remove_a_coupon(client, small, config):
    make_coupon("WELCOME10", min_order_amount="499", max_discount="150")
    add(client, small, 3)

    applied = client.post("/cart/coupon/", {"code": "welcome10"})

    assert applied["Location"] == CART
    assert messages_of(applied)[-1] == ("success", "", "Coupon WELCOME10 applied.")
    assert Cart.objects.get().coupon.code == "WELCOME10"

    removed = client.post("/cart/coupon/remove/")

    assert messages_of(removed)[-1] == ("success", "", "Coupon WELCOME10 removed.")
    assert Cart.objects.get().coupon is None


def test_expired_coupon_shows_an_error(client, small):
    make_coupon("OLD10", valid_until=timezone.now() - timedelta(days=1))
    add(client, small, 1)

    response = client.post("/cart/coupon/", {"code": "OLD10"}, follow=True)

    content = response.content.decode()
    assert '<li class="error"><span>Coupon OLD10 has expired.</span></li>' in content
    assert Cart.objects.get().coupon is None


@pytest.mark.parametrize(
    ("code", "message"),
    [("", "Please enter a valid coupon code."), ("X" * 31, "Please enter a valid coupon code.")],
)
def test_coupon_form_errors(client, small, code, message):
    add(client, small, 1)

    response = client.post("/cart/coupon/", {"code": code})

    assert messages_of(response)[-1] == ("error", "", message)


def test_coupon_without_a_cart(client):
    make_coupon("WELCOME10")

    response = client.post("/cart/coupon/", {"code": "WELCOME10"})

    assert messages_of(response) == [
        ("error", "", "Add something to your cart before applying a coupon.")
    ]
    assert Cart.objects.count() == 0


# ---------- The cart page ----------


def test_cart_page_lines_totals_and_free_delivery(client, config, small, large):
    make_image(small.product, is_primary=True)
    add(client, small, 2)
    add(client, large, 1)

    response = client.get(CART)

    content = response.content.decode()
    assert response.context["item_count"] == 3
    assert '<meta name="robots" content="noindex">' in content
    assert '250 g <span aria-hidden="true">&middot;</span> ₹199 each' in content
    assert '<span class="visually-hidden">Line total: </span>₹398</p>' in content
    assert '<span class="visually-hidden">Line total: </span>₹699</p>' in content
    assert re.search(r'<img src="/media/products/thumbs/[^"]+\.jpg" alt=""', content)
    assert re.search(
        r"<dt>Subtotal <span class=\"totals-muted\">\(3 items\)</span></dt>\s*<dd>₹1,097</dd>",
        content,
    )
    assert re.search(r'<dt>Delivery</dt>\s*<dd><span class="totals-free">Free</span></dd>', content)
    assert re.search(r"<dt>Total</dt>\s*<dd>₹1,097</dd>", content)
    assert "You've unlocked free delivery" in content
    assert "Discount" not in content


def test_cart_page_below_the_free_delivery_threshold(client, config, small):
    add(client, small, 1)

    content = client.get(CART).content.decode()

    assert re.search(r"<dt>Delivery</dt>\s*<dd>₹60</dd>", content)
    assert re.search(r"<dt>Total</dt>\s*<dd>₹259</dd>", content)
    assert "Add <strong>₹800</strong> more for free delivery" in content
    assert '<span style="width: 19%"></span>' in content  # 199 of 999


def test_applied_coupon_chip_and_discount(client, config, small, large):
    make_coupon("WELCOME10", min_order_amount="499", max_discount="150")
    add(client, small, 2)
    add(client, large, 1)
    client.post("/cart/coupon/", {"code": "WELCOME10"})

    content = client.get(CART).content.decode()

    assert '<p class="coupon-chip">' in content and "WELCOME10</p>" in content
    assert "You save ₹109.70" in content
    assert re.search(r"\(WELCOME10\)</span></dt>\s*<dd>&minus;₹109.70</dd>", content)
    # 1097 - 109.70 = 987.30 is below 999, so delivery is charged again.
    assert re.search(r"<dt>Delivery</dt>\s*<dd>₹60</dd>", content)
    assert re.search(r"<dt>Total</dt>\s*<dd>₹1,047.30</dd>", content)
    # 10% keeps coming off as the order grows: ₹1,110 - ₹111 = ₹999 is the first free one.
    assert "Add <strong>₹13</strong> more for free delivery" in content
    assert 'action="/cart/coupon/remove/"' in content
    assert 'name="code"' not in content  # the code field is replaced by the chip


def test_a_coupon_that_stops_applying_explains_why(client, config, small):
    make_coupon("WELCOME10", min_order_amount="499")
    add(client, small, 3)
    client.post("/cart/coupon/", {"code": "WELCOME10"})
    client.post(f"/cart/update/{CartItem.objects.get().pk}/", {"quantity": 1})

    content = client.get(CART).content.decode()

    assert '<div class="coupon-applied has-error">' in content
    assert "Coupon WELCOME10 needs an order of ₹499 or more. Add ₹300 more to use it." in content
    assert "totals-discount" not in content
    assert Cart.objects.get().coupon.code == "WELCOME10"  # kept: it applies again above ₹499


def test_line_problems_are_shown_but_nothing_is_changed(client, small, medium, large):
    add(client, small, 2)
    add(client, medium, 4)
    add(client, large, 1)
    small.is_active = False
    small.save()
    medium.stock = 3
    medium.save()
    large.stock = 0
    large.save()

    response = client.get(CART, {"x": 1})

    content = response.content.decode()
    assert response.context["has_issues"] is True
    assert "<strong>No longer available</strong> &mdash;" in content
    assert "<strong>Only 3 left</strong> &mdash;" in content
    assert "<strong>Sold out</strong> &mdash;" in content
    medium_line = CartItem.objects.get(variant=medium)
    assert re.search(
        rf'action="/cart/update/{medium_line.pk}/">\s*<input type="hidden" '
        r'name="csrfmiddlewaretoken"[^>]*>\s*<p><strong>Only 3 left</strong> &mdash; '
        r'<button class="link-button" type="submit" name="quantity" value="3">update quantity',
        content,
    )
    assert content.count(">remove it<") == 2
    assert '<button class="btn btn-primary btn-lg btn-block" type="button" disabled>' in content
    assert "Please sort out the items marked above to continue." in content
    assert quantities() == {"250 g": 2, "500 g": 4, "1 kg": 1}  # GET changed nothing


def test_update_quantity_fix_brings_the_line_down_to_the_stock(client, medium):
    add(client, medium, 4)
    medium.stock = 3
    medium.save()
    item = CartItem.objects.get()

    client.post(f"/cart/update/{item.pk}/", {"quantity": 3})

    assert quantities() == {"500 g": 3}
    assert client.get(CART).context["has_issues"] is False


def test_checkout_button_waits_for_the_orders_app(client, small, settings):
    settings.ROOT_URLCONF = "cart.tests.urls_without_checkout"
    add(client, small, 1)

    content = client.get(CART).content.decode()

    assert '<button class="btn btn-primary btn-lg btn-block" type="button" disabled>' in content
    assert '<p class="checkout-note">Checkout opens soon.</p>' in content


def test_checkout_button_switches_on_once_checkout_exists(client, small, settings):
    settings.ROOT_URLCONF = "cart.tests.urls_with_checkout"
    add(client, small, 1)

    content = client.get(CART).content.decode()

    assert '<a class="btn btn-primary btn-lg btn-block" href="/checkout/">' in content
    assert "Checkout opens soon" not in content
    assert " disabled>" not in content.split('class="checkout-actions"')[1].split("</section>")[0]


def test_checkout_stays_off_while_a_line_has_a_problem(client, small, settings):
    settings.ROOT_URLCONF = "cart.tests.urls_with_checkout"
    add(client, small, 1)
    small.stock = 0
    small.save()

    content = client.get(CART).content.decode()

    assert 'href="/checkout/"' not in content
    assert "Please sort out the items marked above to continue." in content


def test_stepper_limits(client, small, large):
    add(client, small, 1)
    add(client, large, 3)
    small_line = CartItem.objects.get(variant=small)
    large_line = CartItem.objects.get(variant=large)

    content = client.get(CART).content.decode()

    minus_small = re.search(
        rf'action="/cart/update/{small_line.pk}/">.*?(<button class="cart-qty-btn"[^>]*>)',
        content,
        re.S,
    ).group(1)
    assert 'value="0"' in minus_small and minus_small.endswith(" disabled>")
    plus_large = re.findall(rf'action="/cart/update/{large_line.pk}/">.*?</form>', content, re.S)[0]
    assert 'name="quantity" value="4" disabled>' in plus_large
    assert "That's all we have in stock" in content


def test_empty_cart(client):
    response = client.get(CART)

    content = response.content.decode()
    assert response.status_code == 200
    assert "<h2>Your cart is empty</h2>" in content
    assert re.search(r'<a class="btn btn-primary" href="/shop/">Browse pickles', content)
    assert "Order summary" not in content
    assert Cart.objects.count() == 0


def test_cart_page_is_never_cached(client):
    assert "no-store" in client.get(CART)["Cache-Control"]


def test_cart_page_query_count(client, config, small, medium, django_assert_max_num_queries):
    make_image(small.product, is_primary=True)
    add(client, small, 1)
    add(client, medium, 2)

    # Session, cart + coupon, lines, photos, the site settings (read once per request) and the
    # header's category menu.
    with django_assert_max_num_queries(6):
        response = client.get(CART)

    assert response.status_code == 200


def test_cart_page_query_count_signed_in(
    client, config, small, medium, django_user_model, django_assert_max_num_queries
):
    client.force_login(django_user_model.objects.create_user("asha@example.com", "pw"))
    make_image(small.product, is_primary=True)
    add(client, small, 1)
    add(client, medium, 2)

    # The same six, plus the user.
    with django_assert_max_num_queries(7):
        response = client.get(CART)

    assert response.status_code == 200


def test_site_settings_are_read_once_per_request(client, config, small):
    add(client, small, 1)

    with CaptureQueriesContext(connection) as queries:
        client.get(CART)

    assert sum("core_siteconfig" in query["sql"] for query in queries.captured_queries) == 1


# ---------- Totals count only what can be bought ----------


def test_totals_leave_out_what_can_not_be_bought(client, config, small, medium, large):
    add(client, small, 2)  # ₹398
    add(client, medium, 4)
    add(client, large, 1)
    medium.stock = 3  # counted as 3 x ₹379 = ₹1,137
    medium.save()
    large.stock = 0  # left out
    large.save()

    response = client.get(CART)

    content = response.content.decode()
    assert response.context["totals"].subtotal == Decimal("1535.00")
    assert '<p class="page-meta">7 items</p>' in content  # the cart itself
    assert re.search(r"Subtotal <span class=\"totals-muted\">\(5 items\)</span></dt>", content)
    assert (
        '<p class="totals-excluded">Totals exclude items that need your attention.</p>' in content
    )
    assert '<button class="btn btn-primary btn-lg btn-block" type="button" disabled>' in content


def test_no_exclusion_note_without_problems(client, config, small):
    add(client, small, 1)

    assert "totals-excluded" not in client.get(CART).content.decode()


def test_coupon_minimum_counts_only_what_can_be_bought(client, small, large):
    make_coupon("WELCOME10", min_order_amount="499")
    add(client, small, 1)
    add(client, large, 1)
    large.stock = 0
    large.save()

    response = client.post("/cart/coupon/", {"code": "WELCOME10"})

    assert messages_of(response)[-1] == (
        "error",
        "",
        "Coupon WELCOME10 needs an order of ₹499 or more. Add ₹300 more to use it.",
    )


def test_applied_coupon_stops_counting_a_line_that_sold_out(client, config, small, large):
    make_coupon("WELCOME10", min_order_amount="499")
    add(client, small, 1)
    add(client, large, 1)
    client.post("/cart/coupon/", {"code": "WELCOME10"})
    large.stock = 0
    large.save()

    content = client.get(CART).content.decode()

    assert "Coupon WELCOME10 needs an order of ₹499 or more. Add ₹300 more to use it." in content


def test_free_delivery_bar_is_an_accessible_progressbar(client, config, small):
    add(client, small, 1)

    content = client.get(CART).content.decode()

    assert (
        '<div class="free-delivery-bar" role="progressbar" aria-label="Progress towards free '
        'delivery" aria-valuemin="0" aria-valuemax="100" aria-valuenow="19" '
        'aria-valuetext="₹199 of ₹999 towards free delivery">'
    ) in content


def test_unlocked_free_delivery_bar(client, config, large):
    add(client, large, 2)

    content = client.get(CART).content.decode()

    assert 'aria-valuenow="100" aria-valuetext="Free delivery unlocked"' in content


# ---------- Messages ----------


def test_quantity_updates_confirm_on_their_line(client, small):
    add(client, small, 1)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": 3})

    assert messages_of(response)[-1] == (
        "success",
        f"at-line-{item.pk}",
        "Updated Mango Pickle (250 g) to 3.",
    )
    page = client.get(CART).content.decode()
    assert (
        f'<li class="success" data-target="line-{item.pk}">'
        "<span>Updated Mango Pickle (250 g) to 3.</span></li>"
    ) in page
    assert re.search(
        rf'<li class="cart-line" id="line-{item.pk}">.*?'
        r'<ul class="messages cart-line-messages" data-message-slot hidden></ul>\s*</li>',
        page,
        re.S,
    )


def test_stock_warnings_go_to_their_line(client, large):
    add(client, large, 1)
    item = CartItem.objects.get()

    response = client.post(f"/cart/update/{item.pk}/", {"quantity": 9})

    assert messages_of(response)[-1] == (
        "warning",
        f"at-line-{item.pk}",
        "We only have 3 of Mango Pickle (1 kg) in stock, so your cart has 3.",
    )


def test_card_add_errors_are_shown_on_the_card(client, small):
    small.stock = 0
    small.save()
    card = f"product-{small.product_id}"

    response = add(client, small, 1, next=f"/shop/#{card}")

    assert response["Location"] == f"/shop/#{card}"
    assert messages_of(response) == [
        ("error", f"at-{card}", "Sorry, Mango Pickle (250 g) is sold out right now.")
    ]


def test_messages_keep_list_semantics_and_are_announced(client, small):
    add(client, small, 1)

    page = client.get(CART).content.decode()

    assert '<div class="visually-hidden" role="status" id="announce-status"></div>' in page
    assert '<div class="visually-hidden" role="alert" id="announce-alert"></div>' in page
    assert re.search(r'<div class="container" data-messages>\s*<ul class="messages">', page)
    assert '<ul class="messages" role=' not in page


def test_fix_buttons_name_the_product_and_size(client, small, medium):
    add(client, small, 1)
    add(client, medium, 4)
    small.is_active = False
    small.save()
    medium.stock = 3
    medium.save()

    content = client.get(CART).content.decode()

    assert (
        'update quantity<span class="visually-hidden"> of Mango Pickle, 500 g to 3</span>'
    ) in content
    assert (
        'remove it<span class="visually-hidden"> from your cart: Mango Pickle, 250 g</span>'
    ) in content


def test_product_names_in_messages_are_escaped(client, small):
    small.product.name = "<b>Hot</b> Pickle"
    small.product.save()

    response = add(client, small, 1, follow=True)

    content = response.content.decode()
    assert "Added &lt;b&gt;Hot&lt;/b&gt; Pickle (250 g) to your cart." in content
    assert "<b>Hot</b>" not in content
