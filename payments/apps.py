from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "payments"
    verbose_name = "Payments"

    def ready(self):
        # Registers the Razorpay settings deployment check:
        # https://docs.djangoproject.com/en/5.2/topics/checks/
        from . import checks  # noqa: F401
