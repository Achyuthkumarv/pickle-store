"""Admin for the email-login user and the address book.
https://docs.djangoproject.com/en/5.2/topics/auth/customizing/
https://docs.djangoproject.com/en/5.2/ref/contrib/admin/

Emails typed here follow the account rules (accounts.forms.AccountEmailField: NFKC, lower case,
plain ASCII), and one that already belongs to an account in any case is refused once, with the
same neutral message as everywhere else (accounts.models.EMAIL_TAKEN). Phone numbers are shown
with the shop's one format (core.templatetags.phone.format_phone).
"""

from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.db import models
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html

from core.templatetags.phone import format_phone

from .forms import AdminUserChangeForm, AdminUserCreationForm
from .models import Address, User


class AddressInline(admin.TabularInline):
    model = Address
    extra = 0
    fields = ("full_name", "phone", "line1", "line2", "city", "state", "pincode", "is_default")
    formfield_overrides = {models.CharField: {"widget": forms.TextInput(attrs={"size": 14})}}


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = AdminUserChangeForm
    add_form = AdminUserCreationForm
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "phone")}),
        ("Orders", {"fields": ("orders_link",)}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2"),
            },
        ),
    )
    list_display = ("email", "first_name", "last_name", "mobile", "order_count", "is_staff")
    ordering = ("email",)
    search_fields = ("email", "first_name", "last_name", "phone")
    readonly_fields = ("orders_link",)
    inlines = [AddressInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(order_count=Count("orders", distinct=True))

    def get_inlines(self, request, obj):
        return self.inlines if obj is not None else []  # no addresses on the "Add user" page

    @admin.display(description="mobile number", ordering="phone")
    def mobile(self, obj):
        return format_phone(obj.phone)

    @admin.display(description="orders", ordering="order_count")
    def order_count(self, obj):
        return obj.order_count

    @admin.display(description="orders placed while logged in")
    def orders_link(self, obj):
        count = getattr(obj, "order_count", None)
        if count is None:
            count = obj.orders.count()
        if not count:
            return "None yet"
        url = f"{reverse('admin:orders_order_changelist')}?user__id__exact={obj.pk}"
        return format_html('<a href="{}">{} order{}</a>', url, count, "" if count == 1 else "s")


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ("full_name", "user", "city", "state", "pincode", "mobile", "is_default")
    list_filter = ("is_default", "state")
    search_fields = ("full_name", "phone", "city", "pincode", "user__email")
    raw_id_fields = ("user",)
    list_select_related = ("user",)

    @admin.display(description="mobile number", ordering="phone")
    def mobile(self, obj):
        return format_phone(obj.phone)
