"""Store settings, pages, testimonials and contact-form messages in the admin.
https://docs.djangoproject.com/en/5.2/ref/contrib/admin/
"""

import json
from urllib.parse import quote

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.contrib.sites.models import Site
from django.db import models
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from core.templatetags.phone import format_phone

from . import fonts, theme
from .models import ContactMessage, Page, SiteConfig, Testimonial

# The site's address comes from settings (SITE_URL / SITE_DOMAIN; core.apps sets the Site row after
# every migrate), so an edit on the admin's "Sites" page would be undone at the next deploy: hidden.
if admin.site.is_registered(Site):
    admin.site.unregister(Site)


def https_links(db_field, **kwargs):
    """Form fields for SiteConfigForm: web links typed without a scheme get https:// (the Django
    6.0 default; passing assume_scheme silences the 5.2 deprecation warning).
    https://docs.djangoproject.com/en/5.2/ref/forms/fields/#urlfield"""
    if isinstance(db_field, models.URLField):
        kwargs.setdefault("assume_scheme", "https")
    return db_field.formfield(**kwargs)


class SiteConfigForm(forms.ModelForm):
    """Plain-language help under each setting (the model's own help texts stay as they are):
    https://docs.djangoproject.com/en/5.2/topics/forms/modelforms/#overriding-the-default-fields"""

    class Meta:
        model = SiteConfig
        formfield_callback = https_links
        fields = (
            "store_name",
            "tagline",
            "logo",
            "low_stock_threshold",
            "theme_preset",
            "color_primary",
            "color_accent",
            "color_neutral",
            "font_pairing",
            "radius",
            "color_mode",
            "motion",
            "favicon",
            "logo_dark",
            "phone",
            "whatsapp_number",
            "support_email",
            "order_alert_email",
            "business_address",
            "fssai_number",
            "gstin",
            "flat_shipping_charge",
            "free_shipping_threshold",
            "delivery_estimate_text",
            "cod_enabled",
            "cod_charge",
            "instagram_url",
            "facebook_url",
            "ga_measurement_id",
            "announcement_text",
            "is_store_open",
        )
        labels = {
            "low_stock_threshold": "Low-stock warning at",
            "whatsapp_number": "WhatsApp number",
            "flat_shipping_charge": "Delivery charge (₹)",
            "free_shipping_threshold": "Free delivery from (₹)",
            "delivery_estimate_text": "Delivery time",
            "cod_enabled": "Offer Cash on Delivery",
            "cod_charge": "COD charge (₹)",
            "instagram_url": "Instagram link",
            "facebook_url": "Facebook link",
            "announcement_text": "Announcement",
            "is_store_open": "Store is open for orders",
        }
        widgets = {
            "business_address": forms.Textarea(attrs={"rows": 3, "cols": 60}),
            # A native colour picker; it sends #rrggbb, which the model's validator accepts.
            "color_primary": forms.TextInput(attrs={"type": "color"}),
            "color_accent": forms.TextInput(attrs={"type": "color"}),
            "color_neutral": forms.TextInput(attrs={"type": "color"}),
        }
        help_texts = {
            "store_name": "Shown at the top of every page, in emails, on invoices and here.",
            "tagline": "One short line about the store, shown in the footer and to search engines.",
            "logo": (
                "Optional. Without a logo the store's first letter is shown on the primary colour."
            ),
            "theme_preset": (
                "A starting point: picking one fills in the colours, fonts, corners and animation "
                "below, which you can then change."
            ),
            "color_primary": "Buttons, links and the main brand colour.",
            "color_accent": "Small highlights: labels, stars, the keyboard focus ring.",
            "color_neutral": (
                "Tints the page background and greys. Warm (beige) or cool (blue-grey) neutrals "
                "change the whole mood; text stays readable either way."
            ),
            "font_pairing": " ".join(
                f"{pairing.label}: {pairing.description}" for pairing in fonts.PAIRINGS.values()
            ),
            "radius": "How rounded buttons, fields, photos and cards are.",
            "color_mode": ("Light, dark, or following each visitor's phone or computer setting."),
            "motion": (
                "Visitors who ask their device for less motion always get none, whatever is "
                "chosen here."
            ),
            "favicon": (
                "The small icon in browser tabs: a square PNG (at least 64 × 64) or an SVG, under "
                "100 KB. Leave empty to use the store's first letter on the primary colour."
            ),
            "logo_dark": (
                "Optional: a light version of the logo for dark mode. Without it the normal logo "
                "is used."
            ),
            "low_stock_threshold": (
                "When a size has this many jars or fewer, its product page says “Only 3 left” "
                "and the dashboard lists it under Low stock."
            ),
            "phone": (
                "Customers can tap it to call you. Shown on the site, in emails and on invoices."
            ),
            "whatsapp_number": (
                "With the country code, e.g. +91 98765 43210. The site and emails then show "
                "WhatsApp links to message you. Leave empty to hide WhatsApp."
            ),
            "support_email": (
                "Customers' replies to order emails and contact-form messages arrive here."
            ),
            "order_alert_email": (
                "You are emailed here about every new order. Leave empty to use the support email."
            ),
            "business_address": "Printed on invoices and in the footer.",
            "fssai_number": (
                "Your FSSAI licence or registration number. Food sellers must show it: it is "
                "printed on invoices, at checkout and in the footer."
            ),
            "gstin": "Only if you are registered for GST. Printed on invoices and in the footer.",
            "flat_shipping_charge": (
                "Delivery charge in rupees for orders below the free-delivery amount."
            ),
            "free_shipping_threshold": (
                "Orders of this amount or more (after coupon discounts) get free delivery."
            ),
            "delivery_estimate_text": "Shown on product pages, at checkout and in order emails.",
            "cod_enabled": "Let customers pay in cash when the parcel arrives.",
            "cod_charge": "Extra charge in rupees for Cash on Delivery orders. 0 for none.",
            "instagram_url": "The full link to your Instagram page. Leave empty to hide the icon.",
            "facebook_url": "The full link to your Facebook page. Leave empty to hide the icon.",
            "ga_measurement_id": (
                "Google Analytics 4 measurement ID, e.g. G-XXXXXXXXXX. Leave empty for no "
                "analytics."
            ),
            "announcement_text": (
                "A short message in a bar at the top of every page, e.g. “Diwali orders close on "
                "28 October”. Leave empty to hide the bar."
            ),
            "is_store_open": (
                "Untick to pause orders, e.g. while you are away: customers can still browse, "
                "but checkout is closed."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        presets = {
            key: {field: getattr(preset, field) for field in theme.THEME_FIELDS}
            for key, preset in theme.PRESETS.items()
        }
        if "theme_preset" in self.fields:
            # static/js/admin.js fills the fields below from these when the style changes.
            self.fields["theme_preset"].widget.attrs["data-theme-presets"] = json.dumps(presets)
        for name in theme.THEME_FIELDS:
            if name in self.fields:
                self.fields[name].required = False

    def clean(self):
        """Blank look-and-feel fields take the chosen style's values."""
        data = super().clean()
        preset = theme.PRESETS.get(data.get("theme_preset")) or theme.DEFAULT_PRESET
        for name in theme.THEME_FIELDS:
            if name in self.fields and not data.get(name):
                data[name] = getattr(preset, name)
                setattr(self.instance, name, data[name])
        return data


@admin.register(SiteConfig)
class SiteConfigAdmin(admin.ModelAdmin):
    """One row of settings (SiteConfig.get()): it can't be deleted or added twice, and the menu
    link opens the settings form straight away."""

    form = SiteConfigForm
    list_display = ("store_name", "is_store_open", "cod_enabled", "support_email")
    # Social links typed without a scheme become https:// (Django 6.0 default; silences the 5.2
    # deprecation warning): https://docs.djangoproject.com/en/5.2/ref/forms/fields/#urlfield
    formfield_overrides = {models.URLField: {"assume_scheme": "https"}}
    readonly_fields = ("whatsapp_status", "theme_preview")
    fieldsets = (
        ("Store", {"fields": ("store_name", "tagline", "logo", "low_stock_threshold")}),
        (
            "Look and feel",
            {
                "description": (
                    "Colours, fonts and shapes for the whole shop and its emails. Save, then "
                    "open the shop to see them."
                ),
                "fields": (
                    "theme_preset",
                    ("color_primary", "color_accent", "color_neutral"),
                    "font_pairing",
                    "radius",
                    "color_mode",
                    "motion",
                    "favicon",
                    "logo_dark",
                    "theme_preview",
                ),
            },
        ),
        (
            "Contact",
            {
                "fields": (
                    "phone",
                    "whatsapp_number",
                    "support_email",
                    "order_alert_email",
                    "business_address",
                )
            },
        ),
        ("Legal: FSSAI and GST", {"fields": ("fssai_number", "gstin")}),
        (
            "Delivery and Cash on Delivery",
            {
                "fields": (
                    "flat_shipping_charge",
                    "free_shipping_threshold",
                    "delivery_estimate_text",
                    "cod_enabled",
                    "cod_charge",
                )
            },
        ),
        (
            "Social media and analytics",
            {"fields": ("instagram_url", "facebook_url", "ga_measurement_id")},
        ),
        ("Announcement bar and store status", {"fields": ("announcement_text", "is_store_open")}),
        ("WhatsApp order updates", {"fields": ("whatsapp_updates_enabled", "whatsapp_status")}),
    )

    def has_add_permission(self, request):
        return not SiteConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="WhatsApp connection")
    def whatsapp_status(self, config):
        """Whether the server has the WhatsApp Business details (settings, not this form)."""
        from notifications.whatsapp import is_configured

        if is_configured():
            return "Connected: the server has the WhatsApp Business details."
        return (
            "Not connected yet: the server needs the WhatsApp Business details (your developer "
            "adds them; see docs/WHATSAPP_SETUP.md). Until then no WhatsApp messages are sent, "
            "even with the box above ticked, and checkout doesn't offer them."
        )

    @admin.display(description="Preview")
    def theme_preview(self, config):
        """The saved colours as the engine expands them, and what to know about them."""
        built = theme.build(config)

        def strip(name, colours):
            swatches = format_html_join(
                "",
                '<span class="theme-swatch" style="background:{}" title="{} {}: {}"></span>',
                ((colour, name, step, colour) for step, colour in colours.items()),
            )
            return format_html('<div class="theme-strip"><span>{}</span>{}</div>', name, swatches)

        notes = theme.contrast_notes(config)
        notes_html = format_html_join(
            "", '<li class="theme-note is-{}">{}</li>', ((level, text) for level, text in notes)
        )
        return format_html(
            '<div class="theme-preview">{}{}{}<ul class="theme-notes">{}</ul>'
            '<p><a href="{}" target="_blank" rel="noopener">View the shop</a></p></div>',
            strip("Primary", built.primary),
            strip("Accent", built.accent),
            strip("Neutral", built.neutral),
            notes_html or format_html('<li class="theme-note is-ok">{}</li>', "Contrast is fine."),
            reverse("core:home"),
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        for level, text in theme.contrast_notes(obj):
            (messages.warning if level == "warning" else messages.info)(request, text)

    def changelist_view(self, request, extra_context=None):
        """A list of one row is a detour: open the settings form instead."""
        config = SiteConfig.objects.first()
        if config is not None and self.has_view_permission(request, config):
            return redirect(reverse("admin:core_siteconfig_change", args=[config.pk]))
        return super().changelist_view(request, extra_context)


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "is_published", "updated_at")
    list_filter = ("is_published",)
    search_fields = ("title", "body")
    prepopulated_fields = {"slug": ("title",)}


@admin.register(Testimonial)
class TestimonialAdmin(admin.ModelAdmin):
    list_display = ("name", "city", "rating", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    list_filter = ("is_active", "rating")
    search_fields = ("name", "city", "text")


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    """Messages from the contact form: read-only (they are the customer's words). Opening one
    marks it read; the actions mark several read or unread."""

    list_display = ("name", "email", "phone_number", "created_at", "is_read")
    list_filter = ("is_read",)
    search_fields = ("name", "email", "phone", "message")
    fields = ("name", "email", "phone_number", "message", "created_at", "is_read", "reply")
    readonly_fields = fields
    date_hierarchy = "created_at"
    actions = ["mark_read", "mark_unread"]

    def has_add_permission(self, request):
        return False  # messages only come from the contact form

    def has_change_permission(self, request, obj=None):
        # The message page only shows the message (nothing to edit or save); the list's actions
        # still need "change" (asked with obj=None).
        if obj is not None:
            return False
        return super().has_change_permission(request)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if request.method == "GET" and super().has_change_permission(request):
            try:
                ContactMessage.objects.filter(pk=unquote(object_id), is_read=False).update(
                    is_read=True
                )
            except ValueError:
                pass  # not a message id: Django's view reports it
        return super().change_view(request, object_id, form_url, extra_context)

    @admin.display(description="phone", ordering="phone")
    def phone_number(self, obj):
        return format_phone(obj.phone)  # the shop's one format for phone numbers

    @admin.display(description="reply")
    def reply(self, obj):
        store = SiteConfig.get().store_name
        links = [
            ("Reply by email", f"mailto:{obj.email}?subject={quote(f'Your message to {store}')}")
        ]
        number = format_phone(obj.phone)
        digits = "".join(ch for ch in number if ch.isdigit())
        if number.startswith("+91 ") and len(digits) == 12:
            links += [(f"Call {number}", f"tel:+{digits}"), ("WhatsApp", f"https://wa.me/{digits}")]
        return format_html_join(" · ", '<a href="{}">{}</a>', ((url, text) for text, url in links))

    @admin.action(description="Mark selected messages as read", permissions=["change"])
    def mark_read(self, request, queryset):
        updated = queryset.update(is_read=True)
        self.message_user(request, f"{updated} message(s) marked as read.")

    @admin.action(description="Mark selected messages as unread", permissions=["change"])
    def mark_unread(self, request, queryset):
        updated = queryset.update(is_read=False)
        self.message_user(request, f"{updated} message(s) marked as unread.")
