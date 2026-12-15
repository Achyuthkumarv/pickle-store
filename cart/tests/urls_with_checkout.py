"""The project URLs with a stand-in orders:checkout, to test the cart once checkout exists."""

from django.http import HttpResponse
from django.urls import include, path

from config.urls import urlpatterns as project_urlpatterns


def checkout(request):
    return HttpResponse("checkout")


orders_patterns = ([path("checkout/", checkout, name="checkout")], "orders")

urlpatterns = [
    path("", include(orders_patterns)),
    *[
        pattern
        for pattern in project_urlpatterns
        if getattr(pattern, "namespace", None) != "orders"
    ],
]
