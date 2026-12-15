"""Small helpers that build catalog rows for the tests."""

from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from catalog.models import Category, Product, ProductImage, Review, Variant


def make_category(name="Veg pickles", **fields):
    return Category.objects.create(name=name, **fields)


def veg_category():
    return Category.objects.get_or_create(slug="veg-pickles", defaults={"name": "Veg pickles"})[0]


def make_variant(product, size_label="250 g", price="199.00", stock=10, **fields):
    fields.setdefault("weight_grams", 250)
    if fields.get("compare_at_price") is not None:
        fields["compare_at_price"] = Decimal(fields["compare_at_price"])
    return Variant.objects.create(
        product=product, size_label=size_label, price=Decimal(price), stock=stock, **fields
    )


def make_product(name="Mango Pickle", category=None, price="199.00", stock=10, **fields):
    """A product with one active 250 g variant (pass price=None for no variant)."""
    product = Product.objects.create(name=name, category=category or veg_category(), **fields)
    if price is not None:
        make_variant(product, price=price, stock=stock)
    return product


def make_review(product, rating=5, email=None, is_approved=True, **fields):
    fields.setdefault("name", "Asha")
    fields.setdefault("body", "Tastes just like home.")
    return Review.objects.create(
        product=product,
        rating=rating,
        email=email or f"reader{Review.objects.count()}@example.com",
        is_approved=is_approved,
        **fields,
    )


def image_bytes(size=(2000, 1500), fmt="JPEG", mode="RGB", colour=(200, 120, 40), **save_options):
    buffer = BytesIO()
    Image.new(mode, size, colour).save(buffer, format=fmt, **save_options)
    return buffer.getvalue()


def image_upload(
    name="photo.jpg", size=(2000, 1500), fmt="JPEG", mode="RGB", colour=(200, 120, 40), **options
):
    content_type = "image/png" if fmt == "PNG" else "image/jpeg"
    data = image_bytes(size=size, fmt=fmt, mode=mode, colour=colour, **options)
    return SimpleUploadedFile(name, data, content_type=content_type)


def make_image(product, **fields):
    fields.setdefault("image", image_upload(size=(800, 800)))
    return ProductImage.objects.create(product=product, **fields)
