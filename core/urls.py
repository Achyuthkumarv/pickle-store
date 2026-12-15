from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("about/", views.AboutView.as_view(), name="about"),
    path("contact/", views.ContactView.as_view(), name="contact"),
    path("p/<slug:slug>/", views.PageDetailView.as_view(), name="page"),
    path("robots.txt", views.robots_txt, name="robots_txt"),
    path("favicon.svg", views.favicon, name="favicon"),
]
