from django.apps import AppConfig


class CatalogConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "catalog"
    verbose_name = "Catalog"

    def ready(self):
        # https://docs.djangoproject.com/en/5.2/ref/applications/#django.apps.AppConfig.ready
        from . import signals  # noqa: F401
