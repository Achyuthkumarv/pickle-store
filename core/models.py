from decimal import Decimal
from urllib.parse import quote

from django.core.validators import FileExtensionValidator, MinValueValidator, RegexValidator
from django.db import models
from django.urls import reverse

from . import fonts, theme
from .validators import validate_favicon

# Money settings are never negative: a negative delivery or COD charge would lower every
# order total (cart.services.compute_totals also clamps them, in case a bad value gets in).
NOT_NEGATIVE = [MinValueValidator(Decimal("0.00"), "This can't be negative.")]

HEX_COLOUR = [
    RegexValidator(r"^#[0-9A-Fa-f]{6}$", "Use a colour code like #3F6B2F (# and six characters).")
]

RATING_CHOICES = [(n, f"{n} star{'s' if n > 1 else ''}") for n in range(5, 0, -1)]


class SiteConfig(models.Model):
    """Store-wide settings edited in admin. Always a single row (pk=1): use SiteConfig.get()."""

    store_name = models.CharField(max_length=100, default="Pickle Store")
    tagline = models.CharField(
        max_length=200, blank=True, default="Homemade pickles, made in small batches."
    )
    logo = models.ImageField(upload_to="site/", blank=True)
    phone = models.CharField(max_length=20, blank=True)
    whatsapp_number = models.CharField(
        max_length=20,
        blank=True,
        help_text="Include the country code, e.g. +91 98765 43210. Leave empty to hide WhatsApp.",
    )
    support_email = models.EmailField(
        blank=True, help_text="Contact-form messages are emailed to this address."
    )
    order_alert_email = models.EmailField(
        blank=True, help_text="New-order alerts go here (falls back to the support email)."
    )
    business_address = models.TextField(blank=True)
    fssai_number = models.CharField("FSSAI licence number", max_length=20, blank=True)
    gstin = models.CharField("GSTIN", max_length=15, blank=True)
    flat_shipping_charge = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("60.00"), validators=NOT_NEGATIVE
    )
    free_shipping_threshold = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("999.00"),
        validators=NOT_NEGATIVE,
        help_text="Orders at or above this amount (after discounts) ship free.",
    )
    cod_enabled = models.BooleanField("cash on delivery enabled", default=False)
    cod_charge = models.DecimalField(
        "COD charge",
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=NOT_NEGATIVE,
    )
    delivery_estimate_text = models.CharField(
        max_length=200, default="Usually delivered within 3–5 working days."
    )
    low_stock_threshold = models.PositiveIntegerField(default=5)
    instagram_url = models.URLField(blank=True)
    facebook_url = models.URLField(blank=True)
    ga_measurement_id = models.CharField(
        "GA4 measurement ID",
        max_length=20,
        blank=True,
        # Only "G-" and letters/digits: the ID is written into a script on every page.
        validators=[
            RegexValidator(
                r"^G-[A-Z0-9]{4,16}$",
                "Paste the measurement ID from Google Analytics, e.g. G-ABC123XYZ9.",
            )
        ],
        help_text=(
            "Turns on Google Analytics. Find it in Google Analytics under Admin > Data streams, "
            "e.g. G-ABC123XYZ9. Leave empty to turn it off."
        ),
    )
    announcement_text = models.CharField(
        max_length=200,
        blank=True,
        help_text="Shown in a bar above the header on every page. Leave empty to hide it.",
    )
    is_store_open = models.BooleanField(default=True)
    # Look and feel (core/theme.py turns these into the site's colours, fonts and shapes).
    theme_preset = models.CharField(
        "style", max_length=20, choices=theme.PRESET_CHOICES, default=theme.DEFAULT_PRESET.key
    )
    color_primary = models.CharField(
        "primary colour",
        max_length=7,
        default=theme.DEFAULT_PRESET.color_primary,
        validators=HEX_COLOUR,
    )
    color_accent = models.CharField(
        "accent colour",
        max_length=7,
        default=theme.DEFAULT_PRESET.color_accent,
        validators=HEX_COLOUR,
    )
    color_neutral = models.CharField(
        "neutral tint",
        max_length=7,
        default=theme.DEFAULT_PRESET.color_neutral,
        validators=HEX_COLOUR,
    )
    font_pairing = models.CharField(
        "fonts", max_length=20, choices=fonts.PAIRING_CHOICES, default=fonts.DEFAULT_PAIRING
    )
    radius = models.CharField(
        "corners", max_length=10, choices=theme.RADIUS_CHOICES, default=theme.DEFAULT_PRESET.radius
    )
    color_mode = models.CharField(
        "light or dark",
        max_length=10,
        choices=theme.COLOR_MODE_CHOICES,
        default=theme.DEFAULT_PRESET.color_mode,
    )
    motion = models.CharField(
        "animation",
        max_length=10,
        choices=theme.MOTION_CHOICES,
        default=theme.DEFAULT_PRESET.motion,
    )
    favicon = models.FileField(
        "browser tab icon",
        upload_to="site/",
        blank=True,
        validators=[FileExtensionValidator(["svg", "png"]), validate_favicon],
    )
    logo_dark = models.ImageField("logo for dark backgrounds", upload_to="site/", blank=True)
    # Bumped on every save: the generated theme CSS is cached under it.
    theme_version = models.PositiveIntegerField(default=1, editable=False)

    whatsapp_updates_enabled = models.BooleanField(
        "send order updates on WhatsApp",
        default=False,
        help_text=(
            "Customers who tick “Send me order updates on WhatsApp” at checkout get their "
            "confirmation, shipping, cancellation and refund updates on WhatsApp as well as by "
            "email. Needs the WhatsApp Business settings on the server (docs/WHATSAPP_SETUP.md)."
        ),
    )

    class Meta:
        verbose_name = "site configuration"
        verbose_name_plural = "site configuration"
        # https://docs.djangoproject.com/en/5.2/ref/models/constraints/#checkconstraint
        constraints = [
            models.CheckConstraint(
                condition=models.Q(flat_shipping_charge__gte=0),
                name="siteconfig_shipping_charge_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(free_shipping_threshold__gte=0),
                name="siteconfig_free_shipping_threshold_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(cod_charge__gte=0),
                name="siteconfig_cod_charge_not_negative",
            ),
        ]

    def __str__(self):
        return "Site configuration"

    def save(self, *args, **kwargs):
        self.pk = 1  # singleton: every save updates the same row
        self.theme_version = (self.theme_version or 0) + 1
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = {*update_fields, "theme_version"}
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]

    @property
    def whatsapp_url(self):
        """Click-to-chat link (https://wa.me/<country code + number>), or "" when unset."""
        digits = "".join(ch for ch in self.whatsapp_number if ch.isdigit())
        if len(digits) == 10:  # an Indian mobile number typed without the country code
            digits = "91" + digits
        return f"https://wa.me/{digits}" if digits else ""

    def whatsapp_link(self, text):
        """Click-to-chat link that opens with `text` typed in, or "" when no number is set.

        https://wa.me/<number>?text=<URL-encoded text> (WhatsApp Help Center, "How to use click
        to chat": https://faq.whatsapp.com/5913398998672934).
        """
        url = self.whatsapp_url
        return f"{url}?text={quote(text, safe='')}" if url else ""

    @property
    def has_contact_details(self):
        return bool(self.whatsapp_url or self.phone or self.support_email or self.business_address)

    @property
    def phone_url(self):
        """tel: link for the store phone number, or "" when unset."""
        number = "".join(ch for ch in self.phone if ch.isdigit() or ch == "+")
        return f"tel:{number}" if number else ""


class Page(models.Model):
    """Admin-edited content pages such as the policies (served at /p/<slug>/)."""

    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=200)
    body = models.TextField(
        help_text=(
            "HTML is allowed, for example <h2>, <p>, <ul>, <li>, <a> and <strong>. "
            "Only staff can edit pages."
        )
    )
    is_published = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("core:page", kwargs={"slug": self.slug})


class Testimonial(models.Model):
    name = models.CharField(max_length=100)
    city = models.CharField(max_length=100, blank=True)
    text = models.TextField()
    rating = models.PositiveSmallIntegerField(choices=RATING_CHOICES, default=5)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} ({self.city})" if self.city else self.name


class ContactMessage(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField()
    phone = models.CharField(max_length=15, blank=True)
    message = models.TextField(max_length=5000)
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} <{self.email}>"
