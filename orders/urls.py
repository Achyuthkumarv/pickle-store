from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("checkout/", views.checkout, name="checkout"),
    # Razorpay Checkout for an online order (Phase 5). The verify and webhook endpoints are in
    # payments/urls.py.
    path("checkout/pay/<str:number>/<uuid:token>/", views.pay, name="pay"),
    path("orders/<str:number>/<uuid:token>/", views.detail, name="detail"),
    path("orders/<str:number>/<uuid:token>/invoice/", views.invoice, name="invoice"),
    path("track/", views.track, name="track"),
]
