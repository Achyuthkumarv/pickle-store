"""Search engines and sharing (Phase 8): sitemap.xml, robots.txt, canonical links, sharing
previews, schema.org product data, Google Analytics, the closed-store banner and page costs."""

import json
import re
from decimal import Decimal

import pytest
from django.contrib.sites.models import Site
from django.core.exceptions import ValidationError

from catalog.models import ProductImage, Variant
from catalog.tests.factories import (
    image_upload,
    make_category,
    make_product,
    make_review,
    make_variant,
)
from core.apps import sync_site
from core.models import Page, SiteConfig
from orders.tests.factories import make_order

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _temporary_media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture
def public_site(settings):
    """The store served at https://pickles.example (what production sets)."""
    settings.SITE_URL = "https://pickles.example"
    settings.SITE_DOMAIN = "pickles.example"
    sync_site(sender=None, apps=_apps())
    return settings


def _apps():
    from django.apps import apps

    return apps


def structured_data(content):
    return [
        json.loads(block)
        for block in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', content, re.S
        )
    ]


def meta(content, prop):
    match = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)">', content)
    return match.group(1) if match else None


# ---------- sitemap.xml and robots.txt ----------


def test_the_sitemap_lists_what_customers_can_see_at_the_public_address(client, public_site):
    shown = make_product("Mango Pickle")
    make_product("Old Pickle", is_active=False)
    closed = make_category("Seasonal", is_active=False)
    make_product("Seasonal Pickle", category=closed)
    empty = make_category("Coming soon")
    Page.objects.create(slug="shipping-policy", title="Shipping", body="…", is_published=True)
    Page.objects.create(slug="draft", title="Draft", body="…", is_published=False)

    response = client.get("/sitemap.xml")

    assert response.status_code == 200 and response["Content-Type"] == "application/xml"
    urls = set(re.findall(r"<loc>([^<]+)</loc>", response.content.decode()))
    base = "https://pickles.example"
    assert urls == {
        f"{base}/",
        f"{base}/shop/",
        f"{base}/about/",
        f"{base}/contact/",
        f"{base}{shown.get_absolute_url()}",
        f"{base}{shown.category.get_absolute_url()}",
        f"{base}/p/shipping-policy/",
    }
    assert empty.get_absolute_url() not in response.content.decode()
    assert "<lastmod>" in response.content.decode()


def test_the_sitemap_domain_follows_the_settings_after_every_migrate(settings):
    settings.SITE_DOMAIN = "staging.pickles.example"

    sync_site(sender=None, apps=_apps())

    assert Site.objects.get(pk=settings.SITE_ID).domain == "staging.pickles.example"


def test_robots_txt_keeps_crawlers_out_of_private_pages_and_points_to_the_sitemap(
    client, public_site
):
    response = client.get("/robots.txt")

    body = response.content.decode()
    assert response["Content-Type"].startswith("text/plain")
    for private in ("/manage/", "/cart/", "/checkout/", "/account/", "/orders/", "/track/"):
        assert f"Disallow: {private}\n" in body
    assert body.rstrip().endswith("Sitemap: https://pickles.example/sitemap.xml")


# ---------- <head>: canonical links and sharing previews ----------


def test_listings_point_search_engines_at_the_plain_page(client, public_site):
    for n in range(13):  # two pages of 12
        make_product(f"Pickle {n}")

    filtered = client.get("/shop/?veg=1&sort=price_asc&q=pickle").content.decode()
    page_two = client.get("/shop/?page=2&sort=price_desc").content.decode()

    assert '<link rel="canonical" href="https://pickles.example/shop/">' in filtered
    assert '<link rel="canonical" href="https://pickles.example/shop/?page=2">' in page_two


def test_every_page_has_sharing_previews_with_the_default_picture(client, public_site):
    content = client.get("/").content.decode()

    assert meta(content, "og:type") == "website"
    assert meta(content, "og:url") == "https://pickles.example/"
    assert meta(content, "og:image") == "https://pickles.example/static/img/og-default.jpg"
    assert meta(content, "og:site_name") == SiteConfig.get().store_name
    assert meta(content, "twitter:card") == "summary_large_image"


def test_a_product_shares_its_own_name_description_and_photo(client, public_site):
    product = make_product("Gongura Pickle", short_description="Sorrel leaves, sour and hot.")
    ProductImage.objects.create(product=product, image=image_upload(), is_primary=True)

    content = client.get(product.get_absolute_url()).content.decode()

    assert meta(content, "og:type") == "product"
    assert meta(content, "og:title") == "Gongura Pickle"
    assert meta(content, "og:description") == "Sorrel leaves, sour and hot."
    assert meta(content, "og:image").startswith("https://pickles.example/media/products/")


# ---------- schema.org product data ----------


def test_product_data_has_the_price_range_stock_and_rating(client, public_site):
    product = make_product("Mango Pickle", price=None, short_description="Raw mango, mustard.")
    make_variant(product, size_label="250 g", price="199.00", stock=0)  # sold out
    make_variant(product, size_label="500 g", price="349.00", stock=4)
    make_variant(product, size_label="1 kg", price="649.00", stock=2)
    make_review(product, rating=5)
    make_review(product, rating=4)
    make_review(product, rating=1, is_approved=False)

    data = structured_data(client.get(product.get_absolute_url()).content.decode())

    item, crumbs = data
    assert item["@type"] == "Product" and item["name"] == "Mango Pickle"
    assert item["url"] == f"https://pickles.example{product.get_absolute_url()}"
    assert item["offers"] == {
        "@type": "AggregateOffer",
        "priceCurrency": "INR",
        "lowPrice": "349.00",  # the cheapest size in stock
        "highPrice": "649.00",
        "offerCount": 3,
        "availability": "https://schema.org/InStock",
        "url": item["url"],
    }
    assert item["aggregateRating"]["ratingValue"] == "4.5"
    assert item["aggregateRating"]["reviewCount"] == 2
    assert [entry["name"] for entry in crumbs["itemListElement"]] == [
        "Home",
        "Shop",
        product.category.name,
        "Mango Pickle",
    ]


def test_a_sold_out_product_says_so_and_shows_no_rating_without_reviews(client, public_site):
    product = make_product("Lemon Pickle", stock=0)

    item = structured_data(client.get(product.get_absolute_url()).content.decode())[0]

    assert item["offers"]["availability"] == "https://schema.org/OutOfStock"
    assert item["offers"]["lowPrice"] == "199.00"
    assert "aggregateRating" not in item


def test_product_data_can_not_break_out_of_its_script_element(client, public_site):
    name = 'Chilli </script><script>alert("x")</script> & Co'
    product = make_product(name)

    content = client.get(product.get_absolute_url()).content.decode()

    assert '</script><script>alert("x")' not in content
    assert "\\u003C/script\\u003E\\u003Cscript\\u003E" in content
    assert structured_data(content)[0]["name"] == name


# ---------- Private pages and analytics ----------


def test_private_pages_are_kept_out_of_search_results(client):
    assert '<meta name="robots" content="noindex">' in client.get("/cart/").content.decode()
    assert "noindex" not in client.get("/shop/").content.decode()


def test_analytics_only_with_an_id_and_never_on_pages_with_a_private_token(client):
    config = SiteConfig.get()
    order = make_order(lines=[(make_product().variants.get(), 1)])

    assert "googletagmanager" not in client.get("/").content.decode()

    config.ga_measurement_id = "G-ABC123XYZ9"
    config.save()
    home = client.get("/").content.decode()
    assert "https://www.googletagmanager.com/gtag/js?id=G-ABC123XYZ9" in home
    # escapejs writes "-" as \u002D inside the script string (same value in the browser).
    assert 'gtag("config", "G\\u002DABC123XYZ9")' in home
    for private in (order.get_absolute_url(), order.get_invoice_url()):
        response = client.get(private)
        assert response.status_code == 200
        assert "googletagmanager" not in response.content.decode()


@pytest.mark.parametrize("value", ["UA-12345-1", 'G-1"</script>', "g-abc123", "G-12"])
def test_the_analytics_id_must_look_like_one(value):
    config = SiteConfig.get()
    config.ga_measurement_id = value

    with pytest.raises(ValidationError) as error:
        config.full_clean()

    assert "ga_measurement_id" in error.value.message_dict


# ---------- A closed store, and what pages cost ----------


def test_a_closed_store_says_so_on_every_page_but_still_lets_people_browse(client):
    config = SiteConfig.get()
    product = make_product()
    notice = "We're not taking orders right now."

    assert notice not in client.get("/").content.decode()
    config.is_store_open = False
    config.save()

    for url in ("/", "/shop/", product.get_absolute_url(), "/cart/", "/about/"):
        response = client.get(url)
        assert response.status_code == 200 and notice in response.content.decode(), url
    variant = product.variants.get()
    added = client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})
    assert added.status_code == 302
    assert client.get("/cart/").context["cart_item_count"] == 1


def test_pages_stay_within_their_query_budget(client, django_assert_max_num_queries):
    SiteConfig.get()  # a live store always has its settings row
    for n in range(12):
        product = make_product(f"Pickle {n}", is_featured=n < 8)
        make_variant(product, size_label="1 kg", price=Decimal("599.00"), stock=5)
        make_review(product)
    product = Variant.objects.first().product

    with django_assert_max_num_queries(8):
        assert client.get("/shop/").status_code == 200
    with django_assert_max_num_queries(8):
        assert client.get(product.get_absolute_url()).status_code == 200
    client.post("/cart/add/", {"variant_id": product.variants.first().pk, "quantity": 1})
    with django_assert_max_num_queries(6):
        assert client.get("/cart/").status_code == 200
