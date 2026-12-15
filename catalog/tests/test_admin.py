from pathlib import Path

import pytest
from django.conf import settings
from PIL import Image

from catalog.models import Product, Review

from .factories import image_upload, make_image, make_product, make_review, make_variant

pytestmark = pytest.mark.django_db


def inline_management(prefix, total, initial=0):
    return {
        f"{prefix}-TOTAL_FORMS": str(total),
        f"{prefix}-INITIAL_FORMS": str(initial),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }


def product_form(category, **overrides):
    data = {
        "name": "Tomato Pickle",
        "slug": "",
        "category": str(category.pk),
        "short_description": "Tangy tomato thokku.",
        "description": "",
        "ingredients": "Tomato, tamarind, chilli",
        "shelf_life": "",
        "storage_instructions": "",
        "is_veg": "on",
        "spice_level": "medium",
        "is_active": "on",
        **inline_management("variants", 2),
        "variants-0-size_label": "250 g",
        "variants-0-weight_grams": "250",
        "variants-0-price": "189.00",
        "variants-0-compare_at_price": "",
        "variants-0-sku": "",
        "variants-0-stock": "12",
        "variants-0-is_active": "on",
        "variants-1-size_label": "500 g",
        "variants-1-weight_grams": "500",
        "variants-1-price": "349.00",
        "variants-1-compare_at_price": "399.00",
        "variants-1-sku": "",
        "variants-1-stock": "6",
        "variants-1-is_active": "on",
        **inline_management("images", 1),
        "images-0-image": image_upload("tomato.jpg", size=(2400, 1800)),
        "images-0-alt_text": "Jar of tomato pickle",
        "images-0-sort_order": "0",
        "images-0-is_primary": "on",
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize(
    "url",
    [
        "/manage/catalog/category/",
        "/manage/catalog/category/add/",
        "/manage/catalog/product/",
        "/manage/catalog/product/add/",
        "/manage/catalog/variant/",
        "/manage/catalog/variant/add/",
        "/manage/catalog/review/",
        "/manage/catalog/review/add/",
    ],
)
def test_catalog_admin_pages_render(admin_client, url):
    make_review(make_product())

    assert admin_client.get(url).status_code == 200


def test_product_change_page_shows_the_thumbnail_preview(admin_client):
    product = make_product()
    photo = make_image(product)

    response = admin_client.get(f"/manage/catalog/product/{product.pk}/change/")

    assert response.status_code == 200
    assert (
        f'<img src="{photo.thumbnail.url}" alt="" width="80" height="80"'
        in response.content.decode()
    )


def test_admin_adds_a_product_with_two_sizes_and_a_photo(admin_client):
    category = make_product().category

    response = admin_client.post("/manage/catalog/product/add/", product_form(category))

    assert response.status_code == 302, (
        response.context["adminform"].errors if response.context else ""
    )
    product = Product.objects.get(name="Tomato Pickle")
    assert product.slug == "tomato-pickle"
    assert [(v.size_label, str(v.price), v.stock) for v in product.variants.all()] == [
        ("250 g", "189.00", 12),
        ("500 g", "349.00", 6),
    ]
    photo = product.images.get()
    thumbnail = Path(settings.MEDIA_ROOT) / photo.thumbnail.name
    assert photo.thumbnail.name.startswith("products/thumbs/") and thumbnail.is_file()
    with Image.open(Path(settings.MEDIA_ROOT) / photo.image.name) as main:
        assert main.width <= 1600
    with Image.open(thumbnail) as thumb:
        assert max(thumb.size) <= 600


def test_admin_rejects_a_compare_at_price_below_the_price(admin_client):
    category = make_product().category
    data = product_form(category, **{"variants-1-compare_at_price": "300.00"})

    response = admin_client.post("/manage/catalog/product/add/", data)

    assert response.status_code == 200
    assert "Must be higher than the price" in response.content.decode()
    assert not Product.objects.filter(name="Tomato Pickle").exists()


def test_stock_summary_adds_up_active_sizes(admin_client):
    product = make_product("Mango Pickle", stock=10)
    make_variant(product, size_label="500 g", stock=5)
    make_variant(product, size_label="1 kg", stock=100, is_active=False)

    content = admin_client.get("/manage/catalog/product/").content.decode()

    assert '<td class="field-stock_summary">15</td>' in content


@pytest.mark.parametrize(
    ("action", "field", "expected"),
    [
        ("activate", "is_active", True),
        ("deactivate", "is_active", False),
        ("feature", "is_featured", True),
        ("unfeature", "is_featured", False),
    ],
)
def test_product_actions(admin_client, action, field, expected):
    product = make_product(is_active=not expected, is_featured=not expected)

    # Sorted by the stock column, to prove the annotated queryset can still be updated.
    response = admin_client.post(
        "/manage/catalog/product/?o=5", {"action": action, "_selected_action": [product.pk]}
    )

    assert response.status_code == 302
    product.refresh_from_db()
    assert getattr(product, field) is expected


@pytest.mark.parametrize(("action", "expected"), [("approve", True), ("unapprove", False)])
def test_review_actions(admin_client, action, expected):
    review = make_review(make_product(), is_approved=not expected)

    admin_client.post(
        "/manage/catalog/review/", {"action": action, "_selected_action": [review.pk]}
    )

    review.refresh_from_db()
    assert review.is_approved is expected


def test_variant_list_edits_price_and_stock_inline(admin_client):
    variant = make_product().variants.get()

    response = admin_client.post(
        "/manage/catalog/variant/",
        {
            **{
                f"form-{key}": value
                for key, value in {
                    "TOTAL_FORMS": "1",
                    "INITIAL_FORMS": "1",
                    "MIN_NUM_FORMS": "0",
                    "MAX_NUM_FORMS": "1000",
                }.items()
            },
            "form-0-id": str(variant.pk),
            "form-0-price": "215.00",
            "form-0-stock": "3",
            "form-0-is_active": "on",
            "_save": "Save",
        },
    )

    assert response.status_code == 302
    variant.refresh_from_db()
    assert (str(variant.price), variant.stock) == ("215.00", 3)


def test_reviews_are_moderated_not_created_publicly(client):
    product = make_product()

    assert client.post(product.get_absolute_url(), {"rating": 5}).status_code == 405
    assert Review.objects.count() == 0


def test_variant_list_is_grouped_by_product_with_compact_inputs(admin_client):
    make_product("Zucchini Pickle", price="99.00")
    make_product("Amla Pickle", price="499.00")

    response = admin_client.get("/manage/catalog/variant/")

    rows = [str(variant.product) for variant in response.context["cl"].result_list]
    assert rows == ["Amla Pickle", "Zucchini Pickle"]
    content = response.content.decode()
    # Compact inputs come from classes that static/css/admin.css sizes (smaller on phones).
    assert 'class="store-input-money"' in content and 'class="store-input-count"' in content


# ---------- Phase 7: stock filter and review moderation ----------


def test_the_stock_filter_lists_low_and_sold_out_sizes_on_sale(admin_client):
    from core.models import SiteConfig

    config = SiteConfig.get()
    config.low_stock_threshold = 4
    config.save()
    product = make_product("Lime Pickle", price=None)
    low = make_variant(product, size_label="250 g", stock=4)
    out = make_variant(product, size_label="500 g", stock=0)
    make_variant(product, size_label="1 kg", stock=5)
    make_variant(product, size_label="2 kg", stock=0, is_active=False)
    hidden = make_product("Hidden Pickle", price=None, is_active=False)
    make_variant(hidden, size_label="250 g", stock=0)

    def listed(level):
        response = admin_client.get("/manage/catalog/variant/", {"stock_level": level})
        return {variant.pk for variant in response.context["cl"].result_list}

    assert listed("low") == {low.pk, out.pk}
    assert listed("out") == {out.pk}
    response = admin_client.get("/manage/catalog/variant/")
    stock_filter = response.context["cl"].filter_specs[0]
    assert stock_filter.title == "stock"
    assert [choice["display"] for choice in stock_filter.choices(response.context["cl"])] == [
        "All",
        "Low: 4 or fewer left",
        "Out of stock",
    ]
    assert response.context["title"] == "Stock & prices"
    assert response.context["cl"].list_editable == ("price", "stock", "is_active")


@pytest.mark.parametrize(("action", "expected"), [("feature", True), ("unfeature", False)])
def test_review_feature_actions(admin_client, action, expected):
    review = make_review(make_product(), is_featured=not expected)

    admin_client.post(
        "/manage/catalog/review/", {"action": action, "_selected_action": [review.pk]}
    )

    review.refresh_from_db()
    assert review.is_featured is expected


def test_featuring_an_unapproved_review_warns_it_stays_hidden(admin_client):
    review = make_review(make_product(), is_approved=False)

    response = admin_client.post(
        "/manage/catalog/review/",
        {"action": "feature", "_selected_action": [review.pk]},
        follow=True,
    )

    notes = [str(message) for message in response.context["messages"]]
    assert notes == [
        "1 review(s) featured.",
        "1 of them is not approved yet, so it stays hidden until approved.",
    ]


def test_reviews_are_approved_and_featured_right_in_the_list(admin_client):
    review = make_review(make_product(), is_approved=False)

    response = admin_client.post(
        "/manage/catalog/review/",
        {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(review.pk),
            "form-0-is_approved": "on",
            "form-0-is_featured": "on",
            "_save": "Save",
        },
    )

    assert response.status_code == 302
    review.refresh_from_db()
    assert review.is_approved is True and review.is_featured is True
