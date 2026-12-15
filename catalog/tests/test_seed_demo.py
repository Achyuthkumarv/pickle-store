from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command

from catalog.management.commands import seed_demo
from catalog.models import Category, Product, ProductImage, Variant

from .factories import image_upload

pytestmark = pytest.mark.django_db


def media_files():
    return sorted(p for p in Path(settings.MEDIA_ROOT).rglob("*") if p.is_file())


def test_seed_demo_creates_the_catalogue_once(monkeypatch):
    monkeypatch.setattr(seed_demo, "IMAGE_SIZE", 240)  # small pictures keep the test fast

    call_command("seed_demo", stdout=StringIO())

    assert set(Category.objects.values_list("slug", flat=True)) == {
        "veg-pickles",
        "non-veg-pickles",
    }
    assert Product.objects.count() == 8
    assert Product.objects.filter(is_featured=True).count() == 4
    assert Product.objects.filter(is_veg=False).count() == 2
    for product in Product.objects.all():
        assert 2 <= product.variants.count() <= 3
        assert product.images.count() == 1
        photo = product.images.get()
        assert photo.is_primary and photo.thumbnail and photo.image.name.endswith(".jpg")
    assert Variant.objects.filter(stock=0).exists()  # an out-of-stock size to demo
    assert Variant.objects.filter(compare_at_price__isnull=False).exists()  # an offer to demo
    assert len(media_files()) == 16  # a resized photo and a thumbnail per product
    assert set(Product.objects.active().values_list("slug", flat=True)) == {
        "avakaya-mango-pickle",
        "lemon-pickle",
        "gongura-pickle",
        "garlic-pickle",
        "red-chilli-pickle",
        "amla-pickle",
        "chicken-pickle",
        "prawn-pickle",
    }

    out = StringIO()
    call_command("seed_demo", stdout=out)

    assert "Created 0 categories, 0 products, 0 sizes, 0 photos." in out.getvalue()
    assert (Category.objects.count(), Product.objects.count()) == (2, 8)
    assert (Variant.objects.count(), ProductImage.objects.count()) == (20, 8)
    assert len(media_files()) == 16


def test_seed_demo_leaves_edited_products_alone(monkeypatch):
    monkeypatch.setattr(seed_demo, "IMAGE_SIZE", 240)
    call_command("seed_demo", stdout=StringIO())
    product = Product.objects.get(slug="lemon-pickle")
    product.name = "Nimmakaya (Lemon) Pickle"
    product.save()
    product.variants.filter(size_label="1 kg").update(price="649.00")

    call_command("seed_demo", stdout=StringIO())

    product.refresh_from_db()
    assert product.name == "Nimmakaya (Lemon) Pickle"
    assert str(product.variants.get(size_label="1 kg").price) == "649.00"


def test_demo_jar_picture():
    from catalog.demo_art import jar_image

    image = jar_image("Red Chilli", (168, 42, 31), size=200, seed=1)

    assert image.size == (200, 200) and image.mode == "RGB"
    assert image.getpixel((2, 2)) == (251, 246, 236)  # cream background in the corner


def test_refresh_resets_demo_rows_and_redraws_photos_without_leaving_old_files(
    monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(seed_demo, "IMAGE_SIZE", 240)
    call_command("seed_demo", stdout=StringIO())
    product = Product.objects.get(slug="red-chilli-pickle")
    product.name = "Renamed by the owner"
    product.save()
    owner_photo = ProductImage.objects.create(
        product=product, image=image_upload(size=(300, 300)), alt_text="Owner's own photo"
    )
    old_names = set(ProductImage.objects.values_list("image", flat=True))
    files_before = len(media_files())

    out = StringIO()
    with django_capture_on_commit_callbacks(execute=True):
        call_command("seed_demo", "--refresh", stdout=out)

    assert "Refreshed 2 categories, 8 products, 20 sizes, 8 photos." in out.getvalue()
    product.refresh_from_db()
    assert product.name == "Red Chilli Pickle"
    assert ProductImage.objects.count() == 9  # redrawn in place, not duplicated
    new_names = set(ProductImage.objects.values_list("image", flat=True))
    assert owner_photo.image.name in new_names  # the owner's photo is untouched
    assert len(old_names - new_names) == 8
    assert len(media_files()) == files_before  # every replaced file was deleted
