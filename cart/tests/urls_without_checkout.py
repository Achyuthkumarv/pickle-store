"""The project URLs without any orders app, to test the cart as it is before checkout exists."""

from config.urls import urlpatterns as project_urlpatterns

urlpatterns = [
    pattern for pattern in project_urlpatterns if getattr(pattern, "namespace", None) != "orders"
]
