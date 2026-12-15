from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from catalog.models import Category, Product, ProductImage, Review, Variant, unique_slug

from .factories import make_category, make_image, make_product, make_review, make_variant

pytestmark = pytest.mark.django_db


# --- Slugs -----------------------------------------------------------------------------------


def test_product_slug_is_generated_from_the_name():
    assert make_product("Avakaya Mango Pickle").slug == "avakaya-mango-pickle"


def test_taken_slugs_get_a_numbered_suffix():
    slugs = [make_product("Lemon Pickle").slug for _ in range(3)]

    assert slugs == ["lemon-pickle", "lemon-pickle-2", "lemon-pickle-3"]


def test_an_explicit_slug_is_kept():
    assert make_product("Lemon Pickle", slug="nimmakaya").slug == "nimmakaya"


def test_resaving_keeps_the_slug():
    product = make_product("Garlic Pickle")
    product.name = "Garlic Pickle (new recipe)"
    product.save()

    product.refresh_from_db()
    assert product.slug == "garlic-pickle"


def test_category_slug_is_generated_and_made_unique():
    first = make_category("Veg pickles")
    second = make_category("Veg Pickles!")

    assert (first.slug, second.slug) == ("veg-pickles", "veg-pickles-2")


def test_slug_falls_back_when_the_name_has_no_latin_letters():
    assert make_product("ఆవకాయ").slug == "pickle"
    assert make_category("ఊరగాయలు").slug == "category"


def test_long_names_still_give_a_unique_slug():
    name = "x" * Product._meta.get_field("name").max_length
    first, second = make_product(name), make_product(name)

    assert (first.slug, second.slug) == (name, f"{name}-2")


def test_unique_slug_trims_to_the_column_length_before_adding_the_suffix():
    max_length = Product._meta.get_field("slug").max_length
    make_product("Taken", slug="a" * max_length)

    slug = unique_slug(Product(), "a" * 300, fallback="pickle")

    assert slug == "a" * (max_length - 2) + "-2"


# --- Variants --------------------------------------------------------------------------------


def test_variant_size_must_be_unique_per_product():
    product = make_product(price=None)
    make_variant(product, size_label="250 g")

    with pytest.raises(IntegrityError), transaction.atomic():
        make_variant(product, size_label="250 g", price="249.00")


def test_the_same_size_label_is_fine_on_another_product():
    make_variant(make_product("A", price=None), size_label="250 g")
    make_variant(make_product("B", price=None), size_label="250 g")

    assert Variant.objects.filter(size_label="250 g").count() == 2


def test_variant_str_and_default_ordering_by_price():
    product = make_product("Mango Pickle", price=None)
    make_variant(product, size_label="1 kg", price="699.00", weight_grams=1000)
    make_variant(product, size_label="250 g", price="199.00")

    assert [str(v) for v in product.variants.all()] == [
        "Mango Pickle — 250 g",
        "Mango Pickle — 1 kg",
    ]


def test_several_variants_may_leave_the_sku_empty_but_skus_are_unique():
    product = make_product(price=None)
    make_variant(product, size_label="250 g", sku=None)
    make_variant(product, size_label="500 g", sku=None)
    make_variant(product, size_label="1 kg", sku="MANGO-1KG")

    with pytest.raises(IntegrityError), transaction.atomic():
        make_variant(product, size_label="2 kg", sku="MANGO-1KG")


def test_compare_at_price_must_be_higher_than_the_price():
    variant = Variant(
        product=make_product(price=None),
        size_label="250 g",
        weight_grams=250,
        price=Decimal("199.00"),
        compare_at_price=Decimal("199.00"),
    )

    with pytest.raises(ValidationError) as excinfo:
        variant.full_clean()
    assert "compare_at_price" in excinfo.value.message_dict

    variant.compare_at_price = Decimal("249.00")
    variant.full_clean()


@pytest.mark.parametrize(
    ("price", "compare_at", "expected"),
    [("199.00", None, 0), ("225.00", "250.00", 10), ("199.00", "249.00", 20), ("699", "799", 12)],
)
def test_discount_percent_is_rounded_down(price, compare_at, expected):
    variant = Variant(
        price=Decimal(price), compare_at_price=Decimal(compare_at) if compare_at else None
    )

    assert variant.discount_percent == expected


@pytest.mark.parametrize(
    ("grams", "expected"), [(250, "250 g"), (1000, "1 kg"), (1500, "1.5 kg"), (10000, "10 kg")]
)
def test_weight_display(grams, expected):
    assert Variant(weight_grams=grams).weight_display == expected


# --- Product queryset and helpers ------------------------------------------------------------


def test_active_needs_an_active_product_category_and_variant():
    visible = make_product("Visible")
    make_product("Switched off", is_active=False)
    make_product("No sizes yet", price=None)
    only_inactive = make_product("Old sizes only", price=None)
    make_variant(only_inactive, is_active=False)
    make_product("Hidden category", category=make_category("Seasonal", is_active=False))

    assert list(Product.objects.active()) == [visible]


def test_active_lists_a_product_once_whatever_its_number_of_variants():
    product = make_product(price=None)
    for size in ("250 g", "500 g", "1 kg"):
        make_variant(product, size_label=size)

    assert list(Product.objects.active()) == [product]


def test_with_prices_and_with_rating_together_give_correct_numbers():
    product = make_product(price=None)
    make_variant(product, size_label="100 g", price="99.00", is_active=False)
    make_variant(product, size_label="250 g", price="199.00")
    make_variant(product, size_label="500 g", price="379.00")
    make_variant(product, size_label="1 kg", price="699.00")
    make_review(product, rating=4)
    make_review(product, rating=5)
    make_review(product, rating=1, is_approved=False)

    annotated = Product.objects.active().with_prices().with_rating().get()

    assert annotated.min_price == Decimal("199.00")
    assert annotated.review_count == 2
    assert annotated.average_rating == Decimal("4.5")


def test_helpers_without_annotations():
    product = make_product(price=None)
    make_variant(product, size_label="100 g", price="99.00", is_active=False)
    make_variant(product, size_label="250 g", price="199.00", stock=0)
    make_variant(product, size_label="500 g", price="379.00", stock=3)
    make_review(product, rating=3)
    make_review(product, rating=4)

    product = Product.objects.get(pk=product.pk)
    assert product.min_price == Decimal("379.00")  # the cheapest size in stock (Phase 3)
    assert [v.size_label for v in product.active_variants] == ["250 g", "500 g"]
    assert product.default_variant.size_label == "500 g"  # cheapest one in stock
    assert product.in_stock is True
    assert product.average_rating == Decimal("3.5")


def test_sold_out_product_has_no_default_variant():
    product = make_product(stock=0)

    assert product.default_variant is None
    assert product.in_stock is False


def test_min_price_prefers_sizes_in_stock_and_falls_back_to_the_cheapest_active_one():
    partly = make_product("Partly sold out", price=None)
    make_variant(partly, size_label="250 g", price="199.00", stock=0)
    make_variant(partly, size_label="500 g", price="379.00", stock=3)
    make_variant(partly, size_label="1 kg", price="99.00", stock=5, is_active=False)
    gone = make_product("All sold out", price=None)
    make_variant(gone, size_label="250 g", price="189.00", stock=0)
    make_variant(gone, size_label="500 g", price="349.00", stock=0)

    annotated = {p.name: p.min_price for p in Product.objects.with_prices()}

    assert annotated == {"Partly sold out": Decimal("379.00"), "All sold out": Decimal("189.00")}
    assert Product.objects.get(pk=partly.pk).min_price == Decimal("379.00")
    assert Product.objects.get(pk=gone.pk).min_price == Decimal("189.00")


def test_average_rating_is_none_without_approved_reviews():
    product = make_product()
    make_review(product, is_approved=False)

    assert Product.objects.get(pk=product.pk).average_rating is None
    assert Product.objects.with_rating().get(pk=product.pk).average_rating is None


def test_spice_score():
    assert [Product(spice_level=level).spice_score for level in Product.SpiceLevel.values] == [
        1,
        2,
        3,
        4,
    ]


def test_primary_image_prefers_the_flagged_photo_then_sort_order():
    product = make_product()
    assert product.primary_image is None

    second = make_image(product, sort_order=2)
    first = make_image(product, sort_order=1)
    assert Product.objects.get(pk=product.pk).primary_image == first

    second.is_primary = True
    second.save()
    assert Product.objects.get(pk=product.pk).primary_image == second


def test_only_one_primary_photo_per_product():
    product = make_product()
    first = make_image(product, is_primary=True)
    second = make_image(product, is_primary=True)

    assert list(ProductImage.objects.filter(is_primary=True)) == [second]
    first.refresh_from_db()
    assert first.is_primary is False


def test_category_on_delete_is_protected():
    product = make_product()

    with pytest.raises(IntegrityError), transaction.atomic():
        product.category.delete()
    assert Category.objects.filter(pk=product.category_id).exists()


# --- Reviews ---------------------------------------------------------------------------------


def test_one_review_per_email_and_product_ignoring_case():
    product = make_product()
    make_review(product, email="Asha@Example.com")

    assert Review.objects.get().email == "asha@example.com"
    with pytest.raises(IntegrityError), transaction.atomic():
        make_review(product, email="asha@example.COM")


def test_the_same_email_may_review_another_product():
    make_review(make_product("A"), email="asha@example.com")
    make_review(make_product("B"), email="asha@example.com")

    assert Review.objects.count() == 2


def test_rating_outside_one_to_five_is_rejected_by_the_database():
    with pytest.raises(IntegrityError), transaction.atomic():
        make_review(make_product(), rating=6)
