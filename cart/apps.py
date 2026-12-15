from django.apps import AppConfig


class CartConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "cart"
    verbose_name = "Coupons & carts"

    def ready(self):
        # Connects the login receiver that merges a guest cart into the customer's cart:
        # https://docs.djangoproject.com/en/5.2/ref/applications/#django.apps.AppConfig.ready
        from . import signals  # noqa: F401
