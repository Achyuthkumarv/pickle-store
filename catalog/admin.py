"""Catalog admin. Options and actions: https://docs.djangoproject.com/en/5.2/ref/contrib/admin/"""

from django import forms
from django.contrib import admin, messages
from django.db import models, transaction
from django.db.models import OuterRef, Subquery, Sum
from django.forms.models import BaseInlineFormSet, BaseModelFormSet
from django.utils.html import format_html

from cart.services import purchasable_variants
from core.admin_forms import CheckedSeenValuesMixin, SeenValuesFormSetMixin, SeenValuesMixin
from core.models import SiteConfig

from .models import Category, Product, ProductImage, Review, Variant

# Narrow number boxes (static/css/admin.css sizes them, smaller on phones).
MONEY_INPUT = forms.NumberInput(attrs={"class": "store-input-money", "inputmode": "decimal"})
COUNT_INPUT = forms.NumberInput(attrs={"class": "store-input-count", "inputmode": "numeric"})
# What the size forms guard against changes made while the page was open (core.admin_forms):
# a sale lowers stock between opening the page and pressing Save.
SIZE_FIELDS = (
    "size_label",
    "weight_grams",
    "price",
    "compare_at_price",
    "sku",
    "stock",
    "is_active",
)


class SizeForm(SeenValuesMixin, forms.ModelForm):
    """A size (Variant) on the product page or in the Stock & prices list: only what the person
    changed is saved, and a stock or price that changed since the page was opened (a sale, a
    second person) is never overwritten without them seeing it."""

    seen_fields = SIZE_FIELDS

    class Meta:
        model = Variant
        fields = SIZE_FIELDS


class SizeChangeForm(CheckedSeenValuesMixin, SizeForm):
    """One size on its own change page: its row is locked and checked in clean()."""


class SizeInlineFormSet(SeenValuesFormSetMixin, BaseInlineFormSet):
    """The product page's sizes: locked and checked inside the change view's transaction."""


class SizeListFormSet(SeenValuesFormSetMixin, BaseModelFormSet):
    """The Stock & prices list's rows (VariantAdmin.changelist_view adds the transaction)."""


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    prepopulated_fields = {"slug": ("name",)}
    search_fields = ("name",)


class VariantInline(admin.TabularInline):
    model = Variant
    form = SizeForm
    formset = SizeInlineFormSet
    extra = 1
    # Narrower inputs than the admin default (20em) so the whole row fits on a laptop screen:
    # https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.formfield_overrides
    formfield_overrides = {
        models.CharField: {"widget": forms.TextInput(attrs={"size": 10})},
        models.DecimalField: {"widget": MONEY_INPUT},
    }
    fields = (
        "size_label",
        "weight_grams",
        "price",
        "compare_at_price",
        "sku",
        "stock",
        "is_active",
    )


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1
    formfield_overrides = {models.CharField: {"widget": forms.TextInput(attrs={"size": 28})}}
    fields = ("preview", "image", "alt_text", "sort_order", "is_primary")
    readonly_fields = ("preview",)

    @admin.display(description="Preview")
    def preview(self, obj):
        # format_html escapes the URL: https://docs.djangoproject.com/en/5.2/ref/utils/#django.utils.html.format_html
        if obj and obj.thumbnail:
            return format_html(
                '<img src="{}" alt="" width="80" height="80" '
                'style="object-fit: cover; border-radius: 6px;">',
                obj.thumbnail.url,
            )
        return "—"


class InShopFilter(admin.SimpleListFilter):
    """Products customers can see in the shop: Product.objects.active() (an active product in an
    active category with at least one active size). The dashboard's "Products in the shop" tile
    counts exactly these and links here.
    https://docs.djangoproject.com/en/5.2/ref/contrib/admin/filters/#using-a-simplelistfilter
    """

    title = "in the shop"
    parameter_name = "in_shop"

    def lookups(self, request, model_admin):
        return [("yes", "Visible to customers"), ("no", "Hidden from customers")]

    def queryset(self, request, queryset):
        visible = Product.objects.active().values("pk")
        if self.value() == "yes":
            return queryset.filter(pk__in=visible)
        if self.value() == "no":
            return queryset.exclude(pk__in=visible)
        return queryset


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "is_active", "is_featured", "stock_summary")
    list_filter = (InShopFilter, "category", "is_active", "is_featured", "is_veg", "spice_level")
    list_select_related = ("category",)
    search_fields = ("name", "short_description", "ingredients")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [VariantInline, ProductImageInline]
    actions = ["activate", "deactivate", "feature", "unfeature"]
    fieldsets = (
        (None, {"fields": ("name", "slug", "category", "short_description")}),
        (
            "Details shown on the product page",
            {"fields": ("description", "ingredients", "shelf_life", "storage_instructions")},
        ),
        ("Type and visibility", {"fields": ("is_veg", "spice_level", "is_active", "is_featured")}),
    )

    def get_queryset(self, request):
        # A subquery (not a join) so the changelist needs no GROUP BY:
        # https://docs.djangoproject.com/en/5.2/ref/models/expressions/#using-aggregates-within-a-subquery-expression
        stock = (
            Variant.objects.filter(product=OuterRef("pk"), is_active=True)
            .order_by()
            .values("product")
            .annotate(total=Sum("stock"))
            .values("total")
        )
        return super().get_queryset(request).annotate(total_stock=Subquery(stock))

    @admin.display(description="Stock (active sizes)", ordering="total_stock")
    def stock_summary(self, obj):
        return obj.total_stock or 0

    @admin.action(description="Show selected products in the shop", permissions=["change"])
    def activate(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f"{updated} product(s) are now visible in the shop.")

    @admin.action(description="Hide selected products from the shop", permissions=["change"])
    def deactivate(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f"{updated} product(s) are now hidden from the shop.")

    @admin.action(description="Feature selected products on the home page", permissions=["change"])
    def feature(self, request, queryset):
        updated = queryset.update(is_featured=True)
        self.message_user(request, f"{updated} product(s) are now featured.")

    @admin.action(description="Stop featuring selected products", permissions=["change"])
    def unfeature(self, request, queryset):
        updated = queryset.update(is_featured=False)
        self.message_user(request, f"{updated} product(s) are no longer featured.")


def low_stock_threshold(request):
    """SiteConfig.low_stock_threshold, read once per request (core.middleware)."""
    config = getattr(request, "site_config", None) or SiteConfig.get()
    return config.low_stock_threshold


class LowStockFilter(admin.SimpleListFilter):
    """Sizes customers can buy (cart.services.purchasable_variants: an active size of an active
    product in an active category) that are running low or sold out.

    "Low" is stock at or below SiteConfig.low_stock_threshold, sold-out sizes included; the
    dashboard's "Low stock" and "Out of stock" tiles count exactly these and link here.
    https://docs.djangoproject.com/en/5.2/ref/contrib/admin/filters/#using-a-simplelistfilter
    """

    title = "stock"
    parameter_name = "stock_level"

    def lookups(self, request, model_admin):
        threshold = low_stock_threshold(request)
        return [("low", f"Low: {threshold} or fewer left"), ("out", "Out of stock")]

    def queryset(self, request, queryset):
        if self.value() == "low":
            wanted = purchasable_variants().filter(stock__lte=low_stock_threshold(request))
        elif self.value() == "out":
            wanted = purchasable_variants().filter(stock=0)
        else:
            return queryset
        return queryset.filter(pk__in=wanted.values("pk"))


@admin.register(Variant)
class VariantAdmin(admin.ModelAdmin):
    """Quick price and stock edits across all products ("Stock & prices" in the menu).

    Only what was changed on the page is saved, and a row whose stock (or price) changed since
    the page was opened is sent back for review instead of being overwritten: SizeForm and
    SizeListFormSet (core.admin_forms), checked and saved in one transaction.
    """

    list_display = ("size_name", "price", "stock", "is_active")
    list_display_links = ("size_name",)
    list_editable = ("price", "stock", "is_active")
    list_filter = (LowStockFilter, "product__category", "is_active")
    list_select_related = ("product",)
    ordering = ("product__name", "price")
    search_fields = ("product__name", "sku")
    search_help_text = "Product name or SKU."
    autocomplete_fields = ("product",)
    form = SizeChangeForm
    # Compact inputs so the editable list fits a laptop screen (also used by the change form).
    formfield_overrides = {
        models.DecimalField: {"widget": MONEY_INPUT},
        models.PositiveIntegerField: {"widget": COUNT_INPUT},
    }

    @admin.display(description="size", ordering="product__name")
    def size_name(self, variant):
        return f"{variant.product.name} · {variant.size_label}"

    def get_changelist_form(self, request, **kwargs):
        return super().get_changelist_form(request, form=SizeForm, **kwargs)

    def get_changelist_formset(self, request, **kwargs):
        return super().get_changelist_formset(request, formset=SizeListFormSet, **kwargs)

    def changelist_view(self, request, extra_context=None):
        # A title that says what the page is for (instead of "Select size to change").
        extra_context = {"title": "Stock & prices", **(extra_context or {})}
        if request.method == "POST" and "_save" in request.POST:
            # Django checks the edited rows outside a transaction and saves them in one; here
            # both happen in one, so rows locked while comparing them with the page stay locked
            # until they are saved (a sale can't slip in between).
            with transaction.atomic():
                return super().changelist_view(request, extra_context)
        return super().changelist_view(request, extra_context)

    def save_model(self, request, obj, form, change):
        """Write only the fields changed on the page (SizeForm.changed_model_fields)."""
        if change and hasattr(form, "changed_model_fields"):
            fields = form.changed_model_fields()
            if fields:
                obj.save(update_fields=fields)
            return
        super().save_model(request, obj, form, change)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    """Reviews are hidden until approved; tick "approved" or "featured" right in the list and
    press Save, or use the actions for many at once."""

    list_display = (
        "product",
        "name",
        "rating",
        "is_approved",
        "is_featured",
        "is_verified_purchase",
        "created_at",
    )
    list_editable = ("is_approved", "is_featured")
    list_filter = ("is_approved", "is_featured", "rating")
    list_select_related = ("product",)
    search_fields = ("name", "email", "title", "body", "product__name")
    autocomplete_fields = ("product", "user")
    readonly_fields = ("created_at",)
    date_hierarchy = "created_at"
    actions = ["approve", "unapprove", "feature", "unfeature"]

    @admin.action(description="Approve selected reviews (show them)", permissions=["change"])
    def approve(self, request, queryset):
        updated = queryset.update(is_approved=True)
        self.message_user(request, f"{updated} review(s) approved.")

    @admin.action(description="Unapprove selected reviews (hide them)", permissions=["change"])
    def unapprove(self, request, queryset):
        updated = queryset.update(is_approved=False)
        self.message_user(request, f"{updated} review(s) hidden.")

    @admin.action(description="Feature selected reviews", permissions=["change"])
    def feature(self, request, queryset):
        updated = queryset.update(is_featured=True)
        self.message_user(request, f"{updated} review(s) featured.")
        hidden = queryset.filter(is_approved=False).count()
        if hidden:
            self.message_user(
                request,
                f"{hidden} of them {'is' if hidden == 1 else 'are'} not approved yet, so "
                f"{'it stays' if hidden == 1 else 'they stay'} hidden until approved.",
                messages.WARNING,
            )

    @admin.action(description="Stop featuring selected reviews", permissions=["change"])
    def unfeature(self, request, queryset):
        updated = queryset.update(is_featured=False)
        self.message_user(request, f"{updated} review(s) no longer featured.")
