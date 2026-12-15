from django.apps import AppConfig


class OrdersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "orders"
    verbose_name = "Orders"

    def ready(self):
        # Registers the SITE_URL deployment check:
        # https://docs.djangoproject.com/en/5.2/topics/checks/
        from . import checks  # noqa: F401
