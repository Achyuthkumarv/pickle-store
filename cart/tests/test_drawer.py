"""The cart drawer: /cart/drawer/, and add/update/remove answering with the drawer's HTML when
static/js/drawer.js asks (X-Cart-Drawer: 1), while plain form posts keep their redirects."""

import re

from django.contrib.messages import get_messages

from cart.models import CartItem

DRAWER = "/cart/drawer/"
FRAGMENT = {"HTTP_X_CART_DRAWER": "1"}


def add(client, variant, quantity=1, headers=None, **extra):
    data = {"variant_id": variant.pk, "quantity": quantity, **extra}
    return client.post("/cart/add/", data, **(headers or {}))


def test_every_page_has_the_drawer_and_its_address(client, config):
    content = client.get("/").content.decode()

    assert '<dialog class="drawer" id="cart-drawer" aria-labelledby="cart-drawer-title"' in content
    assert 'data-drawer-url="/cart/drawer/"' in content
    assert '<script src="/static/js/drawer.js" defer></script>' in content


def test_empty_drawer(client, config):
    response = client.get(DRAWER)

    content = response.content.decode()
    assert response.status_code == 200
    assert "Your cart is empty." in content
    assert 'data-cart-state data-count="0"' in content
    assert "no-store" in response["Cache-Control"]
    assert "<html" not in content  # a fragment, not a page


def test_drawer_lists_lines_and_totals(client, config, small, medium):
    add(client, small, 2)
    add(client, medium, 1)

    content = client.get(DRAWER).content.decode()

    assert content.count('<li class="drawer-line">') == 2
    assert "Mango Pickle" in content and "250 g" in content and "500 g" in content
    assert "<dt>Subtotal</dt><dd>₹777</dd>" in content
    assert "<dt>Delivery</dt><dd>₹60</dd>" in content
    assert 'href="/checkout/">Checkout <span aria-hidden="true">&middot;</span> ₹837</a>' in content
    assert 'data-cart-state data-count="3"' in content
    assert "Add <strong>₹222</strong> more for free delivery" in content


def test_adding_from_the_drawer_script_answers_with_the_drawer(client, config, small):
    response = add(client, small, 2, FRAGMENT)

    content = response.content.decode()
    assert response.status_code == 200
    assert '<p class="drawer-notice is-success" data-notice="success">' in content
    assert "Added 2 × Mango Pickle (250 g) to your cart." in content
    assert 'data-count="2"' in content
    assert "no-store" in response["Cache-Control"]
    assert list(get_messages(response.wsgi_request)) == []  # nothing left for the next page
    assert CartItem.objects.get().quantity == 2


def test_a_plain_form_post_still_redirects(client, config, small):
    response = add(client, small, 1)

    assert response.status_code == 302 and response.url == "/cart/"
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        "Added Mango Pickle (250 g) to your cart."
    ]


def test_a_refused_add_is_a_400_with_the_reason(client, config, small):
    small.stock = 0
    small.save()

    response = add(client, small, 1, FRAGMENT)

    content = response.content.decode()
    assert response.status_code == 400
    assert 'data-notice="error">Sorry, Mango Pickle (250 g) is sold out right now.</p>' in content
    assert not CartItem.objects.exists()


def test_more_than_in_stock_is_a_warning_in_the_drawer(client, config, large):
    response = add(client, large, 9, FRAGMENT)

    content = response.content.decode()
    assert response.status_code == 200
    assert 'data-notice="warning"' in content
    assert CartItem.objects.get().quantity == 3


def test_buy_now_always_goes_to_checkout(client, config, small):
    response = add(client, small, 1, FRAGMENT, buy_now="1")

    assert response.status_code == 302 and response.url == "/checkout/"


def test_quantity_and_remove_buttons_in_the_drawer(client, config, small, medium):
    add(client, small, 1)
    add(client, medium, 1)
    line = CartItem.objects.get(variant=small)

    response = client.post(f"/cart/update/{line.pk}/", {"quantity": 3}, **FRAGMENT)
    content = response.content.decode()
    assert response.status_code == 200
    assert "Updated Mango Pickle (250 g) to 3." in content
    assert re.search(
        r'<form class="cart-qty cart-qty-sm" method="post" action="/cart/update/\d+/"'
        r" data-drawer-form>",
        content,
    )

    response = client.post(f"/cart/remove/{line.pk}/", **FRAGMENT)
    content = response.content.decode()
    assert "Removed Mango Pickle (250 g) from your cart." in content
    assert content.count('<li class="drawer-line">') == 1
    assert 'data-count="1"' in content


def test_the_drawer_only_shows_this_visitors_cart(client, config, small):
    other = client.__class__()
    add(other, small, 4)

    content = client.get(DRAWER).content.decode()

    assert "Your cart is empty." in content


def test_add_to_cart_forms_are_marked_for_the_drawer(client, config, mango, small):
    shop = client.get("/shop/").content.decode()
    product = client.get(mango.get_absolute_url()).content.decode()

    assert 'action="/cart/add/" data-add-to-cart>' in shop
    assert "data-product-form data-add-to-cart>" in product
    # The phone buy bar submits the same form.
    assert (
        '<button class="btn btn-primary" type="submit" form="buy-box">Add to cart</button>'
        in product
    )
