import re

import pytest
from django.urls import reverse

from catalog.models import Product
from core.models import SiteConfig

from .factories import make_category, make_image, make_product, make_review, make_variant

pytestmark = pytest.mark.django_db

SHOP = "/shop/"


@pytest.fixture
def catalog():
    """Five products across two categories with different types, spice levels and prices."""
    veg = make_category("Veg pickles", sort_order=1)
    non_veg = make_category("Non-veg pickles", sort_order=2)
    products = {
        "mango": make_product(
            "Mango Pickle",
            category=veg,
            price="199.00",
            spice_level="hot",
            ingredients="Raw mango, mustard, red chilli, sesame oil",
        ),
        "lemon": make_product(
            "Lemon Pickle",
            category=veg,
            price="179.00",
            spice_level="mild",
            short_description="Sun-cured lemons",
        ),
        "garlic": make_product("Garlic Pickle", category=veg, price="229.00", spice_level="medium"),
        "chicken": make_product(
            "Chicken Pickle",
            category=non_veg,
            price="399.00",
            is_veg=False,
            spice_level="hot",
            ingredients="Chicken, ginger, GARLIC, lemon juice",
        ),
        "prawn": make_product(
            "Prawn Pickle", category=non_veg, price="449.00", is_veg=False, spice_level="hot"
        ),
    }
    return products


def names(response):
    return [product.name for product in response.context["products"]]


def test_shop_lists_active_products_newest_first(client, catalog):
    make_product("Hidden", is_active=False)

    response = client.get(SHOP)

    assert response.status_code == 200
    assert names(response) == [
        "Prawn Pickle",
        "Chicken Pickle",
        "Garlic Pickle",
        "Lemon Pickle",
        "Mango Pickle",
    ]
    content = response.content.decode()
    assert "₹199" in content
    assert "5 pickles" in content


def test_products_without_an_active_size_or_in_a_hidden_category_are_not_listed(client, catalog):
    old = make_product("Old sizes only", price=None)
    make_variant(old, is_active=False)
    make_product("Seasonal special", category=make_category("Festive", is_active=False))

    assert "Old sizes only" not in names(client.get(SHOP))
    assert "Seasonal special" not in names(client.get(SHOP))


def test_category_page_filters_and_shows_breadcrumbs(client, catalog):
    response = client.get(reverse("catalog:category", kwargs={"slug": "non-veg-pickles"}))

    assert response.status_code == 200
    assert names(response) == ["Prawn Pickle", "Chicken Pickle"]
    content = response.content.decode()
    assert '<nav class="breadcrumbs" aria-label="Breadcrumb">' in content
    assert '<span aria-current="page">Non-veg pickles</span>' in content
    assert "<h1>Non-veg pickles</h1>" in content


def test_category_can_also_come_from_the_query_string(client, catalog):
    response = client.get(SHOP, {"category": "veg-pickles"})

    assert set(names(response)) == {"Mango Pickle", "Lemon Pickle", "Garlic Pickle"}
    assert response.context["base_path"] == "/shop/category/veg-pickles/"


def test_unknown_or_hidden_category_pages_are_404(client, catalog):
    make_category("Festive", is_active=False)

    assert client.get("/shop/category/nope/").status_code == 404
    assert client.get("/shop/category/festive/").status_code == 404


def test_unknown_category_in_the_query_string_is_ignored(client, catalog):
    assert len(names(client.get(SHOP, {"category": "nope"}))) == 5


@pytest.mark.parametrize(
    ("veg", "expected"),
    [
        ("1", {"Mango Pickle", "Lemon Pickle", "Garlic Pickle"}),
        ("0", {"Chicken Pickle", "Prawn Pickle"}),
        (
            "maybe",
            {"Mango Pickle", "Lemon Pickle", "Garlic Pickle", "Chicken Pickle", "Prawn Pickle"},
        ),
    ],
)
def test_veg_filter(client, catalog, veg, expected):
    assert set(names(client.get(SHOP, {"veg": veg}))) == expected


def test_spice_filter_and_invalid_values_are_ignored(client, catalog):
    assert set(names(client.get(SHOP, {"spice": "hot"}))) == {
        "Mango Pickle",
        "Chicken Pickle",
        "Prawn Pickle",
    }
    assert names(client.get(SHOP, {"spice": "mild"})) == ["Lemon Pickle"]
    assert len(names(client.get(SHOP, {"spice": "volcanic"}))) == 5


def test_search_looks_in_name_short_description_and_ingredients(client, catalog):
    assert set(names(client.get(SHOP, {"q": "garlic"}))) == {"Garlic Pickle", "Chicken Pickle"}
    assert names(client.get(SHOP, {"q": "MUSTARD"})) == ["Mango Pickle"]
    assert names(client.get(SHOP, {"q": "sun-cured"})) == ["Lemon Pickle"]
    assert names(client.get(SHOP, {"q": "  lemon   pickle "})) == ["Lemon Pickle"]


def test_filters_combine(client, catalog):
    response = client.get("/shop/category/veg-pickles/", {"spice": "hot", "q": "mango"})

    assert names(response) == ["Mango Pickle"]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("price_asc", ["Lemon", "Mango", "Garlic", "Chicken", "Prawn"]),
        ("price_desc", ["Prawn", "Chicken", "Garlic", "Mango", "Lemon"]),
        ("newest", ["Prawn", "Chicken", "Garlic", "Lemon", "Mango"]),
        ("bogus", ["Prawn", "Chicken", "Garlic", "Lemon", "Mango"]),
    ],
)
def test_sorting(client, catalog, sort, expected):
    response = client.get(SHOP, {"sort": sort})

    assert names(response) == [f"{name} Pickle" for name in expected]


def test_sort_by_price_uses_the_cheapest_active_size(client, catalog):
    make_variant(catalog["prawn"], size_label="100 g", price="99.00", weight_grams=100)
    make_variant(catalog["lemon"], size_label="50 g", price="9.00", is_active=False)

    assert names(client.get(SHOP, {"sort": "price_asc"}))[:2] == ["Prawn Pickle", "Lemon Pickle"]


def test_sort_by_rating_puts_unrated_products_last(client, catalog):
    make_review(catalog["garlic"], rating=5)
    make_review(catalog["mango"], rating=4)
    make_review(catalog["lemon"], rating=5, is_approved=False)

    assert names(client.get(SHOP, {"sort": "rating"}))[:2] == ["Garlic Pickle", "Mango Pickle"]


def test_pagination_shows_12_per_page_and_keeps_the_filters(client):
    for number in range(14):
        make_product(f"Pickle {number:02d}", price=f"{100 + number}.00")

    first = client.get(SHOP, {"sort": "price_asc"})
    second = client.get(SHOP, {"sort": "price_asc", "page": 2})

    assert len(first.context["products"]) == 12
    assert len(second.context["products"]) == 2
    assert first.context["is_paginated"] is True
    assert first.context["querystring"] == "sort=price_asc"
    assert 'href="/shop/?sort=price_asc&amp;page=2"' in first.content.decode()
    assert "Showing 13–14 of 14 pickles" in second.content.decode()
    # The link back to page 1 carries no page parameter.
    assert 'href="/shop/?sort=price_asc">1</a>' in second.content.decode()


def test_querystring_drops_page_and_invalid_values(client, catalog):
    response = client.get(
        SHOP, {"veg": "1", "spice": "nope", "q": "mango", "sort": "price_asc", "page": "1"}
    )

    assert response.context["querystring"] == "q=mango&veg=1&sort=price_asc"
    assert response.context["current_filters"] == {
        "category": "",
        "veg": "1",
        "spice": "",
        "q": "mango",
        "sort": "price_asc",
    }


def test_active_filters_are_chips_with_remove_links(client, catalog):
    response = client.get(
        "/shop/category/veg-pickles/",
        {"veg": "1", "spice": "hot", "q": "mango", "sort": "price_asc"},
    )

    chips = {chip["label"]: chip["remove_url"] for chip in response.context["active_filters"]}
    assert chips == {
        "Veg pickles": "/shop/?q=mango&veg=1&spice=hot&sort=price_asc",
        "Veg only": "/shop/category/veg-pickles/?q=mango&spice=hot&sort=price_asc",
        "Spice: Hot": "/shop/category/veg-pickles/?q=mango&veg=1&sort=price_asc",
        "“mango”": "/shop/category/veg-pickles/?veg=1&spice=hot&sort=price_asc",
    }
    content = response.content.decode()
    assert 'class="filter-chips" aria-label="Active filters"' in content
    assert "Remove filter: </span>Spice: Hot" in content
    assert '<a class="chip-clear" href="/shop/">Clear all</a>' in content


def test_no_chips_without_filters(client, catalog):
    response = client.get(SHOP, {"sort": "price_desc"})

    assert response.context["active_filters"] == []
    assert "filter-chips" not in response.content.decode()


def test_empty_results_offer_a_reset_link(client, catalog):
    response = client.get(SHOP, {"q": "durian"})

    content = response.content.decode()
    assert response.status_code == 200
    assert "No pickles match “durian”" in content
    assert '<a class="btn btn-primary" href="/shop/">Reset filters</a>' in content
    assert "No pickles found" in content


def test_empty_catalogue_message(client):
    content = client.get(SHOP).content.decode()

    assert "Fresh jars are on their way" in content
    assert "Reset filters" not in content


def test_filter_panel_sort_menu_and_shareable_get_forms(client, catalog):
    content = client.get(SHOP, {"veg": "0", "sort": "price_desc"}).content.decode()

    assert '<details class="filters" id="filters" data-filters>' in content
    assert '<form class="filters-form" method="get" action="/shop/" data-skip-empty>' in content
    assert '<input type="hidden" name="sort" value="price_desc">' in content
    assert '<select id="shop-sort" name="sort" data-autosubmit>' in content
    assert '<option value="price_desc" selected>' in content
    assert '<input type="hidden" name="veg" value="0">' in content
    assert 'class="btn btn-outline btn-sm sort-submit" type="submit">Sort</button>' in content
    assert '<input type="radio" name="veg" value="0" checked>' in content


def test_category_links_keep_the_other_filters(client, catalog):
    content = client.get(SHOP, {"spice": "hot"}).content.decode()

    assert 'href="/shop/category/veg-pickles/?spice=hot">Veg pickles</a>' in content
    assert 'href="/shop/?spice=hot" aria-current="page">All pickles</a>' in content


def test_product_card(client, catalog):
    make_variant(catalog["mango"], size_label="1 kg", price="699.00", weight_grams=1000)
    make_image(catalog["mango"], is_primary=True)
    make_review(catalog["mango"], rating=4)

    content = client.get(SHOP).content.decode()

    card = content.split('<article class="product-card">')[-1]  # oldest product: mango
    assert 'href="/shop/mango-pickle/"' in card
    assert re.search(
        r'<img src="/media/products/thumbs/[^"]+\.jpg" alt="" width="600" '
        r'height="600" loading="lazy" decoding="async">',
        card,
    )
    assert '<span class="price-from">From</span> <span class="price-now">₹199</span>' in card
    assert "250 g · 1 kg" in card
    assert '<span class="badge badge-veg">Veg</span>' in card
    assert 'aria-label="Spice level: Hot"' in card
    assert 'aria-label="Rated 4 out of 5"' in card
    # Phase 3: one tap adds the cheapest size in stock; the other sizes are on the product page.
    assert (
        '<form class="product-card-add" method="post" action="/cart/add/" data-add-to-cart>' in card
    )
    assert 'aria-label="Add 250 g of Mango Pickle to cart">' in card
    assert '<a class="product-card-more" href="/shop/mango-pickle/">More sizes' in card


def test_product_card_flags(client, catalog):
    make_variant(catalog["lemon"], size_label="500 g", price="329.00", compare_at_price="399.00")
    catalog["prawn"].variants.update(stock=0)
    variant = catalog["garlic"].variants.get()
    variant.compare_at_price = "299.00"
    variant.save()

    content = client.get(SHOP).content.decode()
    cards = dict(
        re.findall(
            r'href="/shop/([a-z-]+)/" tabindex="-1" aria-hidden="true">(.*?)</a>', content, re.S
        )
    )

    assert "Out of stock" in cards["prawn-pickle"]
    assert "23% off" in cards["garlic-pickle"]  # 229 against 299
    assert "% off" not in cards["lemon-pickle"]  # only the cheapest size decides the flag


def test_shop_needs_few_queries(client, django_assert_max_num_queries):
    SiteConfig.get()
    for number in range(12):
        product = make_product(f"Pickle {number}", price=None)
        make_variant(product, size_label="250 g", price="199.00")
        make_variant(product, size_label="500 g", price="379.00", compare_at_price="399.00")
        make_image(product, is_primary=True)
        make_review(product, rating=5)

    with django_assert_max_num_queries(8):
        response = client.get(SHOP)

    assert len(response.context["products"]) == 12


def test_header_shop_link_is_marked_current(client, catalog):
    shop = client.get(SHOP).content.decode()
    product = client.get("/shop/mango-pickle/").content.decode()

    assert '<a href="/shop/" aria-current="page">Shop</a>' in shop
    assert '<a href="/shop/" aria-current="true">Shop</a>' in product


def test_shop_url_is_linked_from_the_header_and_footer(client):
    content = client.get("/").content.decode()

    assert content.count('href="/shop/"') >= 3  # header, hero, footer, CTA


def test_products_are_listed_once_even_with_many_reviews_and_sizes(client):
    product = make_product("Mango Pickle", price=None)
    for size, price in (("250 g", "199.00"), ("500 g", "379.00"), ("1 kg", "699.00")):
        make_variant(product, size_label=size, price=price)
    for rating in (5, 4, 3):
        make_review(product, rating=rating)

    response = client.get(SHOP)

    assert names(response) == ["Mango Pickle"]
    listed = response.context["products"][0]
    assert (listed.min_price, listed.review_count, listed.average_rating) == (
        Product.objects.get().min_price,
        3,
        4,
    )


def test_search_text_is_capped(client, catalog):
    response = client.get(SHOP, {"q": "mango " * 60})

    assert len(response.context["current_filters"]["q"]) == 100


def test_page_numbers_out_of_range_are_404(client, catalog):
    assert client.get(SHOP, {"page": 99}).status_code == 404
    assert client.get(SHOP, {"page": "abc"}).status_code == 404


@pytest.mark.parametrize("q", ["\x00", "mango\x00", "\x00\x01\x1f", "%00"])
def test_control_characters_in_the_search_do_not_break_the_shop(client, catalog, q):
    response = client.get(SHOP, {"q": q})

    assert response.status_code == 200
    assert "\x00" not in response.context["current_filters"]["q"]


def test_nul_is_removed_before_searching(client, catalog):
    response = client.get(SHOP, {"q": "man\x00go"})

    assert names(response) == ["Mango Pickle"]
    assert response.context["current_filters"]["q"] == "mango"


def test_control_characters_in_other_parameters_are_harmless(client, catalog):
    params = {"veg": "1\x00", "spice": "hot\x00", "sort": "\x00", "category": "\x00"}

    response = client.get(SHOP, params)

    assert response.status_code == 200
    assert response.context["current_filters"]["sort"] == "newest"


def test_tabs_and_line_breaks_become_spaces(client, catalog):
    response = client.get(SHOP, {"q": "lemon\tpickle\n"})

    assert response.context["current_filters"]["q"] == "lemon pickle"


def test_page_one_has_a_single_url(client):
    for number in range(14):
        make_product(f"Pickle {number:02d}")

    content = client.get(SHOP, {"sort": "price_asc", "page": 2}).content.decode()

    assert 'href="/shop/?sort=price_asc" rel="prev"' in content
    assert "page=1" not in content


def test_empty_category_has_its_own_message(client, catalog):
    make_category("Sweet pickles")

    content = client.get("/shop/category/sweet-pickles/").content.decode()

    assert "No pickles in Sweet pickles yet" in content
    assert '<a class="btn btn-primary" href="/shop/">See all pickles</a>' in content
    assert "No pickles match" not in content
    assert "Reset filters" not in content


def test_empty_category_with_a_filter_offers_the_reset(client, catalog):
    content = client.get("/shop/category/non-veg-pickles/", {"veg": "1"}).content.decode()

    assert "No pickles match these filters" in content
    assert "Reset filters" in content
