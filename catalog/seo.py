"""Structured data (JSON-LD) for search engines, and absolute URLs for sharing.

Google reads schema.org Product data from product pages to show price, availability and rating
in results: https://developers.google.com/search/docs/appearance/structured-data/product
Absolute URLs use settings.SITE_URL (the store's public address), never the request's Host.
"""

from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse

SCHEMA = "https://schema.org"


def absolute_url(path):
    """SITE_URL + an absolute path ("/shop/..." or a media/static URL); full URLs pass through."""
    if path.startswith(("http://", "https://")):
        return path
    return settings.SITE_URL.rstrip("/") + path


def share_image_url(config, product=None):
    """The picture shown when a page is shared (WhatsApp, Facebook): the product's main photo,
    else the store logo, else the default share card."""
    if product is not None and product.primary_image is not None:
        return absolute_url(product.primary_image.image.url)
    if config.logo:
        return absolute_url(config.logo.url)
    return absolute_url(static("img/og-default.jpg"))


def product_data(product, config, images):
    """schema.org Product for the product page: price range over the sizes on sale, whether any
    size is in stock, and the approved-review rating when there is one."""
    variants = product.active_variants
    in_stock = [variant for variant in variants if variant.stock > 0]
    priced = in_stock or variants
    url = absolute_url(product.get_absolute_url())
    data = {
        "@context": SCHEMA,
        "@type": "Product",
        "name": product.name,
        "url": url,
        "description": product.short_description or product.description[:500] or product.name,
        "category": product.category.name,
        "brand": {"@type": "Brand", "name": config.store_name},
    }
    if images:
        data["image"] = [absolute_url(image.image.url) for image in images]
    if priced:
        data["offers"] = {
            "@type": "AggregateOffer",
            "priceCurrency": "INR",
            "lowPrice": str(min(variant.price for variant in priced)),
            "highPrice": str(max(variant.price for variant in variants)),
            "offerCount": len(variants),
            "availability": f"{SCHEMA}/{'InStock' if in_stock else 'OutOfStock'}",
            "url": url,
        }
    rating = product.average_rating
    if rating is not None and product.review_count:
        data["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": str(rating),
            "reviewCount": product.review_count,
            "bestRating": 5,
            "worstRating": 1,
        }
    return data


def breadcrumb_data(*crumbs):
    """schema.org BreadcrumbList from (name, path) pairs, first to last."""
    return {
        "@context": SCHEMA,
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": index, "name": name, "item": absolute_url(path)}
            for index, (name, path) in enumerate(crumbs, start=1)
        ],
    }


def product_breadcrumbs(product):
    return breadcrumb_data(
        ("Home", reverse("core:home")),
        ("Shop", reverse("catalog:shop")),
        (product.category.name, product.category.get_absolute_url()),
        (product.name, product.get_absolute_url()),
    )
