"""Catalog: categories, products, size variants, photos and reviews (PLAN.md data model).

Prices and stock live on Variant only. Money is DecimalField(max_digits=10, decimal_places=2).
"""

from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Avg, Count, Exists, Min, OuterRef, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.text import slugify

from core.models import RATING_CHOICES

from .images import MAIN_MAX_SIZE, THUMBNAIL_MAX_SIZE, fitted_size, jpeg_versions

CATEGORY_IMAGE_MAX_SIZE = (1200, 1200)


def unique_slug(instance, source, fallback):
    """slugify(source), made unique for the model by appending -2, -3, ... when taken.

    https://docs.djangoproject.com/en/5.2/ref/utils/#django.utils.text.slugify
    """
    max_length = instance._meta.get_field("slug").max_length
    base = slugify(source)[:max_length].strip("-") or fallback
    others = type(instance)._default_manager.exclude(pk=instance.pk)
    slug, number = base, 2
    while others.filter(slug=slug).exists():
        suffix = f"-{number}"
        slug = f"{base[: max_length - len(suffix)].rstrip('-')}{suffix}"
        number += 1
    return slug


def _stored_file_names(instance, *field_names):
    """{field: file name} as currently saved in the database for this row ({} for a new row)."""
    if instance.pk is None:
        return {}
    stored = type(instance)._default_manager.filter(pk=instance.pk).values(*field_names).first()
    return {name: value or "" for name, value in (stored or {}).items()}


def delete_unreferenced_files(storage, names):
    """Delete stored files that no catalog row points at any more."""
    for name in set(names):
        in_use = (
            ProductImage.objects.filter(Q(image=name) | Q(thumbnail=name)).exists()
            or Category.objects.filter(image=name).exists()
        )
        if not in_use:
            storage.delete(name)


def delete_files_after_commit(storage, names):
    """Remove replaced or deleted files once the database change is committed.

    A rolled-back transaction discards the callback, so files are never lost for rows that
    still exist: https://docs.djangoproject.com/en/5.2/topics/db/transactions/#performing-actions-after-commit
    """
    names = [name for name in names if name]
    if names:
        transaction.on_commit(partial(delete_unreferenced_files, storage, names))


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(
        max_length=120,
        unique=True,
        blank=True,
        help_text="Used in the web address. Leave empty to create it from the name.",
    )
    description = models.TextField(blank=True, help_text="Shown at the top of the category page.")
    image = models.ImageField(upload_to="categories/", blank=True)
    is_active = models.BooleanField(
        default=True, help_text="Untick to hide this category and all of its products."
    )
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(self, self.name, fallback="category")
        stored = _stored_file_names(self, "image").get("image", "")
        if self.image and self.image.name != stored:
            # New upload: store a reasonably sized JPEG instead of a multi-megabyte phone photo.
            self.image.open("rb")
            try:
                (resized,) = jpeg_versions(self.image, CATEGORY_IMAGE_MAX_SIZE)
            finally:
                self.image.close()
            self.image.save(f"{Path(self.image.name).stem or 'category'}.jpg", resized, save=False)
        super().save(*args, **kwargs)
        if stored and stored != self.image.name:
            delete_files_after_commit(self.image.storage, [stored])

    def get_absolute_url(self):
        return reverse("catalog:category", kwargs={"slug": self.slug})


class ProductQuerySet(models.QuerySet):
    def active(self):
        """Visible in the shop: active, in an active category, with at least one active variant.

        Exists() keeps the variant check out of the joins, so aggregates added later by
        with_prices()/with_rating() are not skewed:
        https://docs.djangoproject.com/en/5.2/ref/models/expressions/#exists-subqueries
        """
        active_variants = Variant.objects.filter(product=OuterRef("pk"), is_active=True)
        return self.filter(is_active=True, category__is_active=True).filter(Exists(active_variants))

    def with_prices(self):
        """min_price: the cheapest size in stock, or the cheapest active size when all are sold out.

        Matches Product.default_variant, so a card never says "From ₹189" next to "Add 500 g".
        https://docs.djangoproject.com/en/5.2/ref/models/database-functions/#coalesce
        """
        in_stock = Q(variants__is_active=True, variants__stock__gt=0)
        return self.annotate(
            min_price=Coalesce(
                Min("variants__price", filter=in_stock),
                Min("variants__price", filter=Q(variants__is_active=True)),
            )
        )

    def with_rating(self):
        # distinct=True because with_prices() may also join the variants:
        # https://docs.djangoproject.com/en/5.2/topics/db/aggregation/#combining-multiple-aggregations
        approved = Q(reviews__is_approved=True)
        return self.annotate(
            avg_rating=Avg("reviews__rating", filter=approved),
            review_count=Count("reviews", filter=approved, distinct=True),
        )


class Product(models.Model):
    class SpiceLevel(models.TextChoices):
        MILD = "mild", "Mild"
        MEDIUM = "medium", "Medium"
        HOT = "hot", "Hot"
        EXTRA_HOT = "extra_hot", "Extra hot"

    SPICE_SCORES = {"mild": 1, "medium": 2, "hot": 3, "extra_hot": 4}

    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    name = models.CharField(max_length=150)
    slug = models.SlugField(
        max_length=170,
        unique=True,
        blank=True,
        help_text="Used in the web address. Leave empty to create it from the name.",
    )
    short_description = models.CharField(
        max_length=200, blank=True, help_text="One line shown on product cards."
    )
    description = models.TextField(blank=True)
    ingredients = models.TextField(blank=True)
    shelf_life = models.CharField(
        max_length=100, blank=True, help_text="For example: 6 months from the date of packing."
    )
    storage_instructions = models.TextField(blank=True)
    is_veg = models.BooleanField(
        "vegetarian", default=True, help_text="Untick for non-veg pickles (chicken, prawn, ...)."
    )
    spice_level = models.CharField(
        max_length=10, choices=SpiceLevel.choices, default=SpiceLevel.MEDIUM
    )
    is_featured = models.BooleanField(default=False, help_text="Show on the home page.")
    is_active = models.BooleanField(
        default=True, help_text="Untick to hide the product from the shop."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # When the product last changed (the sitemap's <lastmod>). Changes to its sizes or photos
    # don't touch it.
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(self, self.name, fallback="pickle")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("catalog:product", kwargs={"slug": self.slug})

    # The helpers below read self.variants.all() / self.images.all(), so they cost no queries
    # when the view used prefetch_related("variants", "images").

    @cached_property
    def active_variants(self):
        """Active variants, cheapest first (Variant.Meta.ordering)."""
        return [variant for variant in self.variants.all() if variant.is_active]

    @cached_property
    def min_price(self):
        """Cheapest price in stock, else the cheapest active price (lists annotate the same)."""
        in_stock = [variant.price for variant in self.active_variants if variant.stock > 0]
        return min(in_stock or [variant.price for variant in self.active_variants], default=None)

    @cached_property
    def default_variant(self):
        """The cheapest active variant in stock, or None when everything is sold out."""
        return next((variant for variant in self.active_variants if variant.stock > 0), None)

    @property
    def in_stock(self):
        return any(variant.stock > 0 for variant in self.active_variants)

    @cached_property
    def primary_image(self):
        """The image marked primary, else the first by sort order, else None."""
        images = list(self.images.all())
        primary = next((image for image in images if image.is_primary), None)
        return primary or (images[0] if images else None)

    @cached_property
    def hover_image(self):
        """The next image after the primary one, shown when a product card is hovered; None when
        the product has only one."""
        primary = self.primary_image
        return next((image for image in self.images.all() if image != primary), None)

    @cached_property
    def average_rating(self):
        """Mean approved rating rounded to one decimal (a Decimal), or None without reviews.

        Uses the avg_rating annotation from with_rating() when present.
        """
        if "avg_rating" in self.__dict__:
            value = self.avg_rating
        else:
            value = self.reviews.filter(is_approved=True).aggregate(avg=Avg("rating"))["avg"]
        if value is None:
            return None
        return Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    @property
    def spice_score(self):
        """1 (mild) to 4 (extra hot), for the chilli meter."""
        return self.SPICE_SCORES.get(self.spice_level, 0)


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(
        upload_to="products/%Y/%m/",
        help_text="A JPEG, PNG or WebP photo. It is resized to at most 1600 px and a 600 px "
        "thumbnail is made automatically.",
    )
    thumbnail = models.ImageField(upload_to="products/thumbs/%Y/%m/", blank=True, editable=False)
    alt_text = models.CharField(
        max_length=150,
        blank=True,
        help_text="Describe the photo for screen readers, e.g. 'Jar of mango pickle'.",
    )
    sort_order = models.PositiveIntegerField(default=0)
    is_primary = models.BooleanField(
        "primary photo", default=False, help_text="Shown on product cards."
    )

    class Meta:
        ordering = ["sort_order", "pk"]

    def __str__(self):
        return f"Photo of {self.product}"

    def save(self, *args, **kwargs):
        stored = _stored_file_names(self, "image", "thumbnail")
        if self.image:
            if self.image.name != stored.get("image", ""):
                self._process_image(include_main=True)
            elif not self.thumbnail:
                self._process_image(include_main=False)
        super().save(*args, **kwargs)
        replaced = set(stored.values()) - {self.image.name, self.thumbnail.name}
        delete_files_after_commit(self.image.storage, replaced)
        if self.is_primary:
            # One primary photo per product: the one saved last wins.
            ProductImage.objects.filter(product_id=self.product_id, is_primary=True).exclude(
                pk=self.pk
            ).update(is_primary=False)

    def _process_image(self, include_main):
        """Resize a new upload (max 1600 px) and build the 600 px thumbnail, both JPEG q85.

        Pillow does the work in catalog/images.py (exif_transpose, RGB, thumbnail, JPEG q85):
        https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.thumbnail
        Files are written with FieldFile.save(name, ContentFile, save=False) before the row is
        saved: https://docs.djangoproject.com/en/5.2/ref/models/fields/#django.db.models.fields.files.FieldFile.save
        """
        stem = Path(self.image.name).stem or "photo"
        sizes = [MAIN_MAX_SIZE, THUMBNAIL_MAX_SIZE] if include_main else [THUMBNAIL_MAX_SIZE]
        self.image.open("rb")
        try:
            versions = jpeg_versions(self.image, *sizes)
        finally:
            self.image.close()
        if include_main:
            self.image.save(f"{stem}.jpg", versions[0], save=False)
        self.thumbnail.save(f"{stem}.jpg", versions[-1], save=False)

    @property
    def alt(self):
        return self.alt_text or self.product.name

    @cached_property
    def dimensions(self):
        """(width, height) of the stored photo, read from the file header; None if unreadable."""
        try:
            return self.image.width, self.image.height
        except (OSError, ValueError, TypeError):
            return None

    @property
    def width(self):
        return self.dimensions[0] if self.dimensions else MAIN_MAX_SIZE[0]

    @property
    def height(self):
        return self.dimensions[1] if self.dimensions else MAIN_MAX_SIZE[1]

    @property
    def srcset(self):
        """ "<thumbnail url> 600w, <photo url> 1200w" with the real widths, for <img srcset>."""
        if not self.dimensions or not self.thumbnail:
            return ""
        thumbnail_width = fitted_size(self.dimensions, THUMBNAIL_MAX_SIZE)[0]
        if thumbnail_width >= self.dimensions[0]:
            return f"{self.image.url} {self.dimensions[0]}w"
        return f"{self.thumbnail.url} {thumbnail_width}w, {self.image.url} {self.dimensions[0]}w"


class Variant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    size_label = models.CharField(
        max_length=50, help_text="Shown to customers, e.g. 250 g or 1 kg."
    )
    weight_grams = models.PositiveIntegerField(
        "net weight (grams)", validators=[MinValueValidator(1)]
    )
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Selling price in rupees, inclusive of taxes.",
    )
    compare_at_price = models.DecimalField(
        "compare-at price (MRP)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional. Shown struck through next to the price; must be higher than it.",
    )
    # null=True so several variants can leave the SKU empty without breaking uniqueness:
    # https://docs.djangoproject.com/en/5.2/ref/models/fields/#null
    sku = models.CharField("SKU", max_length=40, unique=True, null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(
        "on sale", default=True, help_text="Untick to stop selling this size (it stays in orders)."
    )

    class Meta:
        ordering = ["price"]
        # "Variant" is shop-software jargon; the owner sells sizes (250 g, 500 g, 1 kg).
        verbose_name = "size"
        verbose_name_plural = "sizes"
        constraints = [
            models.UniqueConstraint(fields=["product", "size_label"], name="uniq_variant_size"),
        ]

    def __str__(self):
        return f"{self.product} — {self.size_label}"

    def clean(self):
        super().clean()
        if (
            self.compare_at_price is not None
            and self.price is not None
            and self.compare_at_price <= self.price
        ):
            raise ValidationError(
                {"compare_at_price": "Must be higher than the price, or left empty."}
            )

    @property
    def is_available(self):
        return self.is_active and self.stock > 0

    @property
    def discount_percent(self):
        """Whole percent saved against compare_at_price, rounded down so it is never overstated."""
        if not self.compare_at_price or self.compare_at_price <= self.price:
            return 0
        return int((self.compare_at_price - self.price) * 100 / self.compare_at_price)

    @property
    def weight_display(self):
        """250 -> "250 g", 1000 -> "1 kg", 1500 -> "1.5 kg"."""
        if self.weight_grams >= 1000:
            kilos = (Decimal(self.weight_grams) / 1000).normalize()
            return f"{kilos:f} kg"
        return f"{self.weight_grams} g"


class Review(models.Model):
    """Customer reviews, posted from the product page (catalog.forms.ReviewForm). Every review is
    saved unapproved; staff approve (and optionally feature) it in the admin."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviews",
    )
    name = models.CharField(max_length=100)
    email = models.EmailField()
    rating = models.PositiveSmallIntegerField(
        choices=RATING_CHOICES, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    title = models.CharField(max_length=150, blank=True)
    body = models.TextField(max_length=3000)
    is_approved = models.BooleanField(default=False)
    is_verified_purchase = models.BooleanField(
        "verified purchase",
        default=False,
        help_text=(
            "Ticked automatically when the reviewer's account or email matches a confirmed "
            "order of this product. Emails aren't checked, so untick it if in doubt."
        ),
    )
    is_featured = models.BooleanField(
        default=False, help_text="Show on the home page (approved reviews only)."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["product", "email"], name="uniq_review_per_email"),
            # https://docs.djangoproject.com/en/5.2/ref/models/constraints/#checkconstraint
            models.CheckConstraint(
                condition=Q(rating__gte=1, rating__lte=5), name="review_rating_1_to_5"
            ),
        ]

    def __str__(self):
        return f"{self.rating}★ {self.product} by {self.name}"

    def save(self, *args, **kwargs):
        # One review per email and product: compare addresses case-insensitively.
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)
