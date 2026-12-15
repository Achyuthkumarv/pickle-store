import re

import pytest

from core.models import SiteConfig

from .factories import (
    image_upload,
    make_category,
    make_image,
    make_product,
    make_review,
    make_variant,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def mango():
    product = make_product(
        "Mango Pickle",
        price=None,
        short_description="Raw mango in mustard and chilli.",
        description="Our signature avakaya.\n\nCured for three weeks.",
        ingredients="Raw mango, sesame oil, mustard",
        shelf_life="6 months from the date of packing",
        storage_instructions="Use a dry spoon.",
        spice_level="hot",
    )
    make_variant(product, size_label="250 g", price="199.00", stock=0)
    make_variant(product, size_label="500 g", price="379.00", stock=25, weight_grams=500)
    make_variant(
        product,
        size_label="1 kg",
        price="699.00",
        compare_at_price="799.00",
        stock=3,
        weight_grams=1000,
    )
    return product


def get(client, product):
    return client.get(product.get_absolute_url())


def test_product_page_ok(client, mango):
    response = get(client, mango)

    assert response.status_code == 200
    content = response.content.decode()
    assert '<h1 class="product-title" id="product-title">Mango Pickle</h1>' in content
    assert "<title>Mango Pickle | " in content
    assert 'content="Raw mango in mustard and chilli."' in content  # meta description
    assert "<p>Our signature avakaya.</p>" in content
    assert "Raw mango, sesame oil, mustard" in content
    assert "6 months from the date of packing" in content
    assert "Use a dry spoon." in content
    assert "250 g, 500 g, 1 kg" in content  # net weights


def test_inactive_hidden_or_unbuyable_products_are_404(client):
    inactive = make_product("Old recipe", is_active=False)
    hidden = make_product("Festive", category=make_category("Festive", is_active=False))
    no_sizes = make_product("Coming soon", price=None)
    make_variant(no_sizes, is_active=False)

    for product in (inactive, hidden, no_sizes):
        assert get(client, product).status_code == 404
    assert client.get("/shop/no-such-pickle/").status_code == 404


def test_default_variant_is_the_cheapest_in_stock(client, mango):
    response = get(client, mango)

    assert response.context["default_variant"].size_label == "500 g"
    assert [v.size_label for v in response.context["variants"]] == ["250 g", "500 g", "1 kg"]


def test_inactive_sizes_are_not_offered(client, mango):
    make_variant(mango, size_label="5 kg", price="2999.00", is_active=False, weight_grams=5000)

    content = get(client, mango).content.decode()

    assert "5 kg" not in content


def test_size_pills_are_radios_with_prices_and_sold_out_sizes_are_disabled(client, mango):
    content = get(client, mango).content.decode()

    radios = re.findall(r'<input type="radio" name="variant_id"[^>]*>', content, re.S)
    assert len(radios) == 3
    sold_out, in_stock, low = radios
    assert " disabled" in sold_out and " checked" not in sold_out
    assert " checked" in in_stock and " disabled" not in in_stock
    assert 'data-price="₹699"' in low and 'data-was="₹799"' in low and 'data-off="12"' in low
    assert 'data-stock-label="Only 3 left"' in low
    # Every pill shows its own size and price, so the page works without JavaScript.
    for size, price in (("250 g", "₹199"), ("500 g", "₹379"), ("1 kg", "₹699")):
        assert (
            f'<span class="variant-size">{size}</span>\n'
            f'                <span class="variant-price">{price}</span>'
        ) in content
    assert '<span class="variant-note">Sold out</span>' in content


def test_buy_form_posts_to_the_cart(client, mango):
    content = get(client, mango).content.decode()

    form = re.search(
        r'<form class="buy-box" id="buy-box" method="post" action="/cart/add/" data-product-form'
        r" data-add-to-cart>(.*?)</form>",
        content,
        re.S,
    ).group(1)
    assert 'name="csrfmiddlewaretoken"' in form
    assert re.search(
        r'<input id="quantity" type="number" name="quantity" value="1" min="1"'
        r'[^>]* max="25"',
        form,
    )
    assert '<button class="btn btn-primary btn-lg" type="submit">' in form
    assert 'type="submit" name="buy_now" value="1">Buy Now</button>' in form
    assert "Cart opens soon" not in content


def test_sold_out_products_keep_the_buttons_disabled(client):
    content = get(client, make_product("Prawn Pickle", stock=0)).content.decode()

    assert '<button class="btn btn-primary btn-lg" type="submit" disabled>' in content
    assert 'name="buy_now" value="1" disabled>Buy Now</button>' in content


def test_rating_summary_markup_is_not_nested_in_a_paragraph(client, mango):
    make_review(mango)

    content = get(client, mango).content.decode()

    assert re.search(r'<div class="rating-summary">\s*<p class="stars"', content)


def test_price_block_for_the_default_size(client, mango):
    content = get(client, mango).content.decode()

    assert '<span class="price-now" data-price-now>₹379</span>' in content
    assert "data-price-was hidden" in content  # 500 g has no compare-at price
    assert "Inclusive of all taxes" in content


def test_compare_at_price_and_discount_badge(client, mango):
    mango.variants.exclude(size_label="1 kg").update(stock=0)

    content = get(client, mango).content.decode()

    assert '<span class="price-now" data-price-now>₹699</span>' in content
    assert "<span data-price-was-amount>₹799</span>" in content
    # One text node: the badge's flex gap must not split "12" from "% off".
    assert '<span class="badge badge-offer" data-price-off>12% off</span>' in content
    assert "data-price-was hidden" not in content


@pytest.mark.parametrize(
    ("stock", "threshold", "expected_state", "expected_label"),
    [(25, 5, "in", "In stock"), (5, 5, "low", "Only 5 left"), (9, 10, "low", "Only 9 left")],
)
def test_stock_line(client, stock, threshold, expected_state, expected_label):
    config = SiteConfig.get()
    config.low_stock_threshold = threshold
    config.save()
    product = make_product("Lemon Pickle", stock=stock)

    content = get(client, product).content.decode()

    assert re.search(
        rf'<p class="stock-status" aria-live="polite" data-stock-status '
        rf'data-state="{expected_state}">{expected_label}</p>',
        content,
    )


def test_sold_out_product_page(client):
    config = SiteConfig.get()
    config.whatsapp_number = "+91 98765 43210"
    config.save()
    product = make_product("Prawn Pickle", stock=0, is_veg=False)

    response = get(client, product)

    content = response.content.decode()
    assert response.context["default_variant"] is None
    assert 'data-state="out">Out of stock</p>' in content
    assert re.search(r'<input id="quantity"[^>]* disabled>', content)
    assert "Ask us on WhatsApp" in content
    assert '<span class="badge badge-nonveg">Non-vegetarian</span>' in content


def test_veg_badge_and_spice_meter(client, mango):
    content = get(client, mango).content.decode()

    assert '<span class="badge badge-veg">Vegetarian</span>' in content
    meter = re.search(
        r'role="img" aria-label="Spice level: Hot">(.*?)</span></span>', content, re.S
    )
    assert meter.group(1).count('class="chilli"') == 3
    assert meter.group(1).count('class="chilli chilli-off"') == 1
    assert meter.group(1).endswith('<span class="spice-label" aria-hidden="true">Hot')


def test_breadcrumbs(client, mango):
    content = get(client, mango).content.decode()

    assert re.search(
        r'<li><a href="/">Home</a></li>\s*<li><a href="/shop/">Shop</a></li>\s*'
        r'<li><a href="/shop/category/veg-pickles/">Veg pickles</a></li>\s*'
        r'<li><span aria-current="page">Mango Pickle</span></li>',
        content,
    )


def test_no_reviews_yet(client, mango):
    make_review(mango, is_approved=False, body="Waiting for moderation")

    content = get(client, mango).content.decode()

    assert "No reviews yet" in content
    assert "Waiting for moderation" not in content


def test_only_approved_reviews_latest_ten_with_average(client, mango):
    for number in range(12):
        make_review(mango, rating=4 if number % 2 else 5, title=f"Review {number}")
    make_review(mango, rating=1, is_approved=False, title="Hidden one")

    response = get(client, mango)

    content = response.content.decode()
    shown = [review.title for review in response.context["approved_reviews"]]
    assert shown == [f"Review {number}" for number in range(11, 1, -1)]
    assert "Hidden one" not in content
    assert "4.5 out of 5 &middot; 12 reviews" in content
    assert 'aria-label="Rated 4.5 out of 5"' in content


def test_average_rating_is_drawn_to_the_nearest_half_star(client, mango):
    for rating in (5, 5, 5, 4, 5, 4):  # average 4.67
        make_review(mango, rating=rating)

    content = get(client, mango).content.decode()

    stars = re.search(
        r'<p class="stars" role="img" aria-label="Rated 4.7 out of 5">(.*?)</p>', content
    )
    assert stars.group(1).count('class="star"') == 4
    assert stars.group(1).count('class="star star-half"') == 1
    assert "4.7 out of 5 &middot; 6 reviews" in content


def test_verified_purchase_label(client, mango):
    make_review(mango, is_verified_purchase=True)

    assert "Verified purchase" in get(client, mango).content.decode()


def test_gallery_shows_the_primary_photo_and_thumbnails(client, mango):
    other = make_image(mango, sort_order=0, alt_text="Open jar")
    primary = make_image(
        mango,
        sort_order=1,
        is_primary=True,
        alt_text="Jar of mango pickle",
        image=image_upload(size=(1800, 1200)),
    )

    content = get(client, mango).content.decode()

    main = re.search(r'<img id="gallery-main"[^>]*>', content).group(0)
    assert f'src="{primary.image.url}"' in main
    # The phone-sized thumbnail and the real width of the stored photo (1600 of 1800 px).
    assert f'srcset="{primary.thumbnail.url} 600w, {primary.image.url} 1600w"' in main
    assert 'sizes="(min-width: 1280px) 584px, ' in main
    assert 'width="1600" height="1067"' in main
    assert 'alt="Jar of mango pickle"' in main and 'fetchpriority="high"' in main
    assert f'href="{other.image.url}" data-gallery-thumb data-srcset="{other.srcset}"' in content
    assert re.search(rf'href="{primary.image.url}"[^>]*aria-current="true"', content)


def test_small_photos_list_a_single_srcset_candidate(mango):
    photo = make_image(mango, image=image_upload(size=(500, 400)))

    assert photo.srcset == f"{photo.image.url} 500w"
    assert (photo.width, photo.height) == (500, 400)


def test_missing_photo_file_does_not_break_the_page(client, mango):
    photo = make_image(mango, is_primary=True)
    photo.image.storage.delete(photo.image.name)

    response = get(client, mango)

    assert response.status_code == 200
    assert 'width="1600" height="1600"' in response.content.decode()


def test_product_page_needs_few_queries(client, mango, django_assert_max_num_queries):
    SiteConfig.get()
    make_image(mango)
    make_review(mango)

    with django_assert_max_num_queries(8):
        assert get(client, mango).status_code == 200


def test_the_review_form_sits_below_the_reviews(client, mango):
    """Phase 8: customers can write a review (catalog/tests/test_review_form.py covers posting)."""
    content = get(client, mango).content.decode()

    assert f'action="{mango.get_absolute_url()}review/"' in content
    assert content.count('name="rating"') == 5  # one radio per star
    assert content.index('id="reviews-title"') < content.index('class="review-form"')
