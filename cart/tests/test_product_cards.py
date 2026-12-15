"""The one-tap "Add" button on product cards (shop and home)."""

import pytest

from catalog.tests.factories import make_product, make_variant

pytestmark = pytest.mark.django_db


def card_for(content, slug):
    return content.split(f'<a class="product-card-media" href="/shop/{slug}/"')[1].split(
        "</article>"
    )[0]


def test_card_adds_one_jar_of_the_cheapest_size_in_stock(client, mango, small):
    content = client.get("/shop/?sort=price_asc").content.decode()

    card = card_for(content, "mango-pickle")
    form_tag = '<form class="product-card-add" method="post" action="/cart/add/" data-add-to-cart>'
    assert form_tag in card
    assert 'name="csrfmiddlewaretoken"' in card
    assert f'<input type="hidden" name="variant_id" value="{small.pk}">' in card
    assert '<input type="hidden" name="quantity" value="1">' in card
    assert (
        f'<input type="hidden" name="next" value="/shop/?sort=price_asc#product-{mango.pk}">'
        in card
    )
    assert (
        '<button class="btn btn-primary btn-sm btn-block" type="submit" '
        'aria-label="Add 250 g of Mango Pickle to cart">'
    ) in card
    assert "<span>Add 250 g</span></button>" in card
    assert 'More sizes<span class="visually-hidden">: Mango Pickle</span></a>' in card


def test_card_skips_sold_out_sizes(client, mango, small, medium):
    small.stock = 0
    small.save()

    card = card_for(client.get("/shop/").content.decode(), "mango-pickle")

    assert f'name="variant_id" value="{medium.pk}"' in card
    assert 'aria-label="Add 500 g of Mango Pickle to cart"' in card


def test_single_size_products_link_to_their_details(client):
    make_product("Lemon Pickle")

    card = card_for(client.get("/shop/").content.decode(), "lemon-pickle")

    assert "<span>Add 250 g</span>" in card
    assert 'View details<span class="visually-hidden">: Lemon Pickle</span></a>' in card
    assert "More sizes" not in card


def test_sold_out_products_show_a_disabled_button(client):
    prawn = make_product("Prawn Pickle", stock=0)
    make_variant(prawn, size_label="500 g", price="849.00", stock=0, weight_grams=500)

    card = card_for(client.get("/shop/").content.decode(), "prawn-pickle")

    assert 'View details<span class="visually-hidden">: Prawn Pickle</span></a>' in card

    assert (
        '<button class="btn btn-outline btn-sm btn-block" type="button" disabled>Sold out</button>'
        in card
    )
    assert "<form" not in card


def test_home_page_cards_come_back_home(client, mango):
    mango.is_featured = True
    mango.save()

    card = card_for(client.get("/").content.decode(), "mango-pickle")

    assert f'<input type="hidden" name="next" value="/#product-{mango.pk}">' in card


def test_card_add_returns_to_the_same_page(client, mango, small):
    response = client.post(
        "/cart/add/", {"variant_id": small.pk, "quantity": 1, "next": "/shop/?veg=1"}, follow=True
    )

    content = response.content.decode()
    assert response.redirect_chain == [("/shop/?veg=1", 302)]
    assert "Added Mango Pickle (250 g) to your cart." in content
    assert '<a class="message-link" href="/cart/">View cart</a>' in content
    assert '<span class="cart-count" id="cart-count" aria-hidden="true">1</span>' in content


def test_the_page_address_in_next_is_escaped(client, mango):
    content = client.get("/shop/", {"q": "mango", "x": '"><b>'}).content.decode()

    assert '"><b>' not in content
    assert f'name="next" value="/shop/?q=mango&amp;x=%22%3E%3Cb%3E#product-{mango.pk}"' in content


# ---------- The price on the card matches the size the button adds ----------


def test_from_price_is_the_cheapest_size_in_stock(client, mango, small):
    small.stock = 0
    small.save()

    card = card_for(client.get("/shop/").content.decode(), "mango-pickle")

    assert '<span class="price-from">From</span> <span class="price-now">₹379</span>' in card
    assert "<span>Add 500 g</span>" in card


def test_all_sold_out_falls_back_to_the_cheapest_active_size(client, mango):
    mango.variants.update(stock=0)

    card = card_for(client.get("/shop/").content.decode(), "mango-pickle")

    assert '<span class="price-now">₹199</span>' in card
    assert ">Sold out</button>" in card
    assert '<span class="product-flag is-muted">Out of stock</span>' in card


def test_mrp_and_offer_flag_describe_the_same_size(client):
    amla = make_product("Amla Pickle", price=None)
    make_variant(amla, size_label="250 g", price="189.00", stock=0, compare_at_price="249.00")
    make_variant(
        amla,
        size_label="500 g",
        price="349.00",
        stock=5,
        compare_at_price="399.00",
        weight_grams=500,
    )

    card = card_for(client.get("/shop/").content.decode(), "amla-pickle")

    assert '<span class="price-now">₹349</span>' in card
    assert '<span class="visually-hidden">MRP </span>₹399</s>' in card
    assert '<span class="product-flag">12% off</span>' in card  # 50 off 399


def test_price_sort_follows_the_price_on_the_card(client, mango, small):
    small.stock = 0  # Mango now starts at ₹379
    small.save()
    make_product("Lemon Pickle", price="300.00")

    response = client.get("/shop/", {"sort": "price_asc"})

    assert [product.name for product in response.context["products"]] == [
        "Lemon Pickle",
        "Mango Pickle",
    ]
