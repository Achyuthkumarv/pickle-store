"""Coupons (edited by the owner) and carts (read-only, to see abandoned carts).

Options: https://docs.djangoproject.com/en/5.2/ref/contrib/admin/
"""

from django.contrib import admin
from django.db import models
from django.db.models import F, Sum

from catalog.templatetags.money import rupee

from .models import Cart, CartItem, Coupon


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "discount_type",
        "value",
        "is_active",
        "used_count",
        "usage_limit",
        "valid_until",
    )
    list_filter = ("is_active", "discount_type")
    search_fields = ("code",)
    readonly_fields = ("used_count",)  # counted by orders (Phase 4), never typed in
    fieldsets = (
        (None, {"fields": ("code", "is_active")}),
        ("Discount", {"fields": ("discount_type", "value", "max_discount", "min_order_amount")}),
        ("Validity", {"fields": ("valid_from", "valid_until", "usage_limit", "used_count")}),
    )


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    can_delete = False
    fields = ("variant", "unit_price", "quantity", "line_total_display")
    readonly_fields = fields

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("variant__product")

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Unit price")
    def unit_price(self, item):
        return rupee(item.variant.price)

    @admin.display(description="Line total")
    def line_total_display(self, item):
        return rupee(item.line_total)


class CartOwnerFilter(admin.SimpleListFilter):
    title = "owner"
    parameter_name = "owner"

    def lookups(self, request, model_admin):
        return [("guest", "Guests"), ("customer", "Customers")]

    def queryset(self, request, queryset):
        if self.value() == "guest":
            return queryset.filter(user__isnull=True)
        if self.value() == "customer":
            return queryset.filter(user__isnull=False)
        return queryset


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    """Read-only: carts are changed by their owners. Old guest carts go with `purge_carts`."""

    list_display = ("__str__", "owner", "jars", "value", "coupon", "updated_at")
    list_filter = (CartOwnerFilter, "updated_at")
    list_select_related = ("user", "coupon")
    search_fields = ("user__email", "coupon__code")
    date_hierarchy = "updated_at"
    fields = ("user", "coupon", "created_at", "updated_at")
    readonly_fields = fields
    inlines = [CartItemInline]

    def get_queryset(self, request):
        # Totals as annotations, so the list needs no query per cart.
        return (
            super()
            .get_queryset(request)
            .annotate(
                jar_count=Sum("items__quantity"),
                cart_value=Sum(
                    F("items__quantity") * F("items__variant__price"),
                    output_field=models.DecimalField(max_digits=12, decimal_places=2),
                ),
            )
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Owner", ordering="user__email")
    def owner(self, cart):
        return cart.user.email if cart.user_id else "Guest"

    @admin.display(description="Jars", ordering="jar_count")
    def jars(self, cart):
        return cart.jar_count or 0

    @admin.display(description="Value (current prices)", ordering="cart_value")
    def value(self, cart):
        return rupee(cart.cart_value or 0)
