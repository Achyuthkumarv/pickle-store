"""Coupons, carts and cart lines (PLAN.md data model).

A customer has one cart (Cart.user). A guest's cart is found through request.session["cart_id"],
never through the session key, which login() cycles (see services.get_cart). Money is
DecimalField(max_digits=10, decimal_places=2) and every amount is rounded to paise; totals are
worked out in services.compute_totals() only.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone

PAISE = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100")


def money(value):
    """A Decimal rounded to paise, half up (the rounding the rupee filter uses)."""
    return Decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)


def normalize_code(code):
    """Coupon codes are compared in capitals without outer spaces: " welcome10 " -> "WELCOME10"."""
    return (code or "").strip().upper()


class Coupon(models.Model):
    class DiscountType(models.TextChoices):
        PERCENT = "percent", "Percentage off"
        FIXED = "fixed", "Fixed amount off"

    code = models.CharField(
        max_length=30,
        unique=True,
        validators=[
            RegexValidator(
                r"^[A-Za-z0-9_-]+$", "Use only letters, digits, hyphens and underscores."
            )
        ],
        help_text="What customers type, e.g. WELCOME10. Saved in capital letters.",
    )
    discount_type = models.CharField(
        max_length=10, choices=DiscountType.choices, default=DiscountType.PERCENT
    )
    value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Percent off (10 means 10%) or rupees off, depending on the discount type.",
    )
    min_order_amount = models.DecimalField(
        "minimum order",
        max_digits=10,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        help_text="Cart subtotal (before delivery) needed to use the coupon. 0 means no minimum.",
    )
    max_discount = models.DecimalField(
        "maximum discount",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Optional cap in rupees for percentage coupons. Leave empty for no cap.",
    )
    valid_from = models.DateTimeField(default=timezone.now)
    valid_until = models.DateTimeField(
        null=True, blank=True, help_text="Leave empty for a coupon that never expires."
    )
    usage_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="How many orders may use this coupon in total. Leave empty for no limit.",
    )
    used_count = models.PositiveIntegerField(
        default=0, help_text="Orders placed with this coupon so far."
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return self.code

    def save(self, *args, **kwargs):
        self.code = normalize_code(self.code)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        # Normalise before the admin form checks uniqueness, so "welcome10" clashes with WELCOME10.
        self.code = normalize_code(self.code)
        errors = {}
        if (
            self.discount_type == self.DiscountType.PERCENT
            and self.value is not None
            and self.value > HUNDRED
        ):
            errors["value"] = "A percentage discount can't be more than 100."
        if self.discount_type == self.DiscountType.FIXED and self.max_discount is not None:
            errors["max_discount"] = (
                "Only percentage coupons use a maximum discount. Leave it empty for fixed amounts."
            )
        if self.valid_until and self.valid_from and self.valid_until <= self.valid_from:
            errors["valid_until"] = "Must be later than the start date."
        if errors:
            raise ValidationError(errors)

    def availability_error(self, now=None):
        """Why the coupon can't be used right now, as a sentence for customers, or None."""
        now = now or timezone.now()
        if not self.is_active:
            return f"Coupon {self.code} is no longer active."
        if self.valid_from and now < self.valid_from:
            return f"Coupon {self.code} isn't valid yet."
        if self.valid_until and now > self.valid_until:
            return f"Coupon {self.code} has expired."
        if self.usage_limit is not None and self.used_count >= self.usage_limit:
            return f"Coupon {self.code} has reached its usage limit."
        return None

    def is_valid_now(self, now=None):
        """Active, within its dates and under its usage limit (the minimum order is not checked)."""
        return self.availability_error(now) is None

    def discount_for(self, subtotal):
        """Rupees off this subtotal, rounded to paise and never more than the subtotal.

        Percentage: subtotal * value / 100, capped by max_discount. Fixed: min(value, subtotal).
        """
        subtotal = Decimal(subtotal)
        if subtotal <= 0:
            return ZERO
        if self.discount_type == self.DiscountType.PERCENT:
            discount = subtotal * self.value / HUNDRED
            if self.max_discount is not None:
                discount = min(discount, self.max_discount)
        else:
            discount = self.value
        return money(min(discount, subtotal))


class Cart(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="cart",
    )
    coupon = models.ForeignKey(
        Coupon, null=True, blank=True, on_delete=models.SET_NULL, related_name="carts"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Cart #{self.pk}"

    # Both read self.items.all(), so they cost no query after prefetch_related("items__variant").

    @property
    def item_count(self):
        """Jars in the cart: the sum of the line quantities."""
        return sum(item.quantity for item in self.items.all())

    @property
    def subtotal(self):
        return money(sum((item.line_total for item in self.items.all()), ZERO))

    def touch(self):
        """Record activity, so services.purge_stale_guest_carts() keeps carts that are in use."""
        self.updated_at = timezone.now()
        Cart.objects.filter(pk=self.pk).update(updated_at=self.updated_at)


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey(
        "catalog.Variant", on_delete=models.CASCADE, related_name="cart_items"
    )
    quantity = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["pk"]  # the order the lines were added in
        constraints = [
            models.UniqueConstraint(fields=["cart", "variant"], name="uniq_cart_variant"),
            # A line with nothing in it is deleted instead (services.set_quantity).
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="cart_item_quantity_at_least_1"
            ),
        ]

    def __str__(self):
        return f"{self.quantity} × {self.variant}"

    @property
    def line_total(self):
        """The current price of the size times the quantity (carts never freeze prices)."""
        return money(self.variant.price * self.quantity)
