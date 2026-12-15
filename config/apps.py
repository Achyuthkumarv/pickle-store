from django.contrib.admin.apps import AdminConfig


class StoreAdminConfig(AdminConfig):
    """Replaces "django.contrib.admin" in INSTALLED_APPS so admin.site is StoreAdminSite."""

    default_site = "config.admin.StoreAdminSite"
