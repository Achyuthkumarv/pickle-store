from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path

from core.sitemaps import SITEMAPS

urlpatterns = [
    path("manage/", admin.site.urls),
    path("shop/", include("catalog.urls")),
    path("cart/", include("cart.urls")),
    path("account/", include("accounts.urls")),
    path("payments/", include("payments.urls")),
    path("notifications/", include("notifications.urls")),
    # https://docs.djangoproject.com/en/5.2/ref/contrib/sitemaps/#initialization
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": SITEMAPS},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    path("", include("orders.urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    # Development only: nginx serves /media/ in production (WhiteNoise never serves media).
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
