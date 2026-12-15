"""sitemap.xml: every page search engines should find.
https://docs.djangoproject.com/en/5.2/ref/contrib/sitemaps/

Links are absolute, built from the current Site's domain (settings.SITE_DOMAIN, see core.apps) and
SITE_URL's scheme, so production lists https:// addresses whatever the request came in on.
Only what customers can see is listed: products in the shop, categories with such products,
published pages. Private pages (cart, checkout, account, orders) are left out and robots.txt
asks crawlers to skip them.
"""

from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.db.models import Exists, OuterRef
from django.urls import reverse

from catalog.models import Category, Product

from .models import Page


class StoreSitemap(Sitemap):
    @property
    def protocol(self):
        return urlsplit(settings.SITE_URL).scheme or "https"


class StaticSitemap(StoreSitemap):
    changefreq = "weekly"
    # URL name: priority (0.0 to 1.0, how important the page is within this site).
    PAGES = {"core:home": 1.0, "catalog:shop": 0.9, "core:about": 0.5, "core:contact": 0.4}

    def items(self):
        return list(self.PAGES)

    def location(self, name):
        return reverse(name)

    def priority(self, name):
        return self.PAGES[name]


class ProductSitemap(StoreSitemap):
    changefreq = "weekly"
    priority = 0.8

    def items(self):
        return Product.objects.active().order_by("pk")

    def lastmod(self, product):
        return product.updated_at


class CategorySitemap(StoreSitemap):
    changefreq = "weekly"
    priority = 0.6

    def items(self):
        in_shop = Product.objects.active().filter(category=OuterRef("pk"))
        return Category.objects.filter(is_active=True).filter(Exists(in_shop)).order_by("pk")


class PageSitemap(StoreSitemap):
    changefreq = "monthly"
    priority = 0.3

    def items(self):
        return Page.objects.filter(is_published=True).order_by("slug")

    def lastmod(self, page):
        return page.updated_at


SITEMAPS = {
    "pages": StaticSitemap,
    "products": ProductSitemap,
    "categories": CategorySitemap,
    "policies": PageSitemap,
}
