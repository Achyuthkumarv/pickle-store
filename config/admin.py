"""
The store's admin site, installed as the default site through StoreAdminConfig.
https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#overriding-the-default-admin-site
Customise it with index_template, each_context(), get_app_list() and get_urls();
never override AdminSite.index().
"""

from django.contrib import admin

from accounts.forms import AdminLoginForm
from core.models import SiteConfig

# The owner's day starts with orders, then products and stock. Apps not listed come last.
APP_ORDER = ["orders", "notifications", "catalog", "accounts", "cart", "core", "payments"]
# Models in the order they are used most within each app (object names); others follow.
MODEL_ORDER = {
    "catalog": ["Product", "Variant", "Category", "Review"],
    "accounts": ["User", "Address"],
    "cart": ["Coupon", "Cart"],
    "core": ["SiteConfig", "ContactMessage", "Page", "Testimonial"],
    "notifications": ["WhatsAppReply", "WhatsAppMessage"],
}
# Menu names that say what the owner comes for (the page titles keep the model's name).
MODEL_LABELS = {("catalog", "Variant"): "Stock & prices (sizes)"}


class StoreAdminSite(admin.AdminSite):
    site_header = "Pickle Store admin"
    site_title = "Pickle Store"
    index_title = "Dashboard"
    # The dashboard: stat tiles above the app list (templates/admin/dashboard.html).
    # https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.AdminSite.index_template
    index_template = "admin/dashboard.html"
    # The shop's login limits on the same counters (accounts.throttle): 10 attempts per visitor
    # and 5 per account in 15 minutes, across /manage/login/ and /account/login/.
    # https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.AdminSite.login_form
    login_form = AdminLoginForm

    def each_context(self, request):
        """The store name from SiteConfig in the header and the browser tab, on every admin page:
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.AdminSite.each_context"""
        context = super().each_context(request)
        config = getattr(request, "site_config", None) or SiteConfig.get()
        context["site_header"] = f"{config.store_name} admin"
        context["site_title"] = config.store_name
        return context

    def get_app_list(self, request, app_label=None):
        """Django's list (apps and models alphabetical), re-ordered by APP_ORDER and MODEL_ORDER:
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.AdminSite.get_app_list"""
        apps = super().get_app_list(request, app_label)
        app_rank = {label: rank for rank, label in enumerate(APP_ORDER)}
        apps.sort(key=lambda app: app_rank.get(app["app_label"], len(APP_ORDER)))
        for app in apps:
            order = MODEL_ORDER.get(app["app_label"], [])
            rank = {name: position for position, name in enumerate(order)}
            app["models"].sort(key=lambda model: rank.get(model["object_name"], len(order)))
            for model in app["models"]:
                label = MODEL_LABELS.get((app["app_label"], model["object_name"]))
                if label:
                    model["name"] = label
        return apps
