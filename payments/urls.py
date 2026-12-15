from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("razorpay/verify/", views.razorpay_verify, name="razorpay_verify"),
    # Register https://<domain>/payments/razorpay/webhook/ in the Razorpay dashboard.
    path("razorpay/webhook/", views.razorpay_webhook, name="razorpay_webhook"),
]
