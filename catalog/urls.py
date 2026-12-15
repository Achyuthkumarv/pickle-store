from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("", views.ShopListView.as_view(), name="shop"),
    path("category/<slug:slug>/", views.ShopListView.as_view(), name="category"),
    path("<slug:slug>/", views.ProductDetailView.as_view(), name="product"),
    path("<slug:slug>/review/", views.ReviewCreateView.as_view(), name="review"),
]
