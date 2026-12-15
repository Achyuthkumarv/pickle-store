from django.conf import settings

from .models import SiteConfig


def site_config(request):
    """Expose the store settings to every template as {{ site_config }}.

    Uses the per-request copy from core.middleware.SiteConfigMiddleware, so a page that also
    reads the settings in its view queries them once; requests built without the middleware
    (RequestFactory in tests) fall back to SiteConfig.get().
    """
    config = getattr(request, "site_config", None)
    return {"site_config": config if config is not None else SiteConfig.get()}


def razorpay(request):
    """{{ razorpay_key_id }}: the public Razorpay key id, and only that.

    The key secret and the webhook secret never reach a template. Checkout.js needs the key id,
    which is not a secret: https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
    """
    return {"razorpay_key_id": settings.RAZORPAY_KEY_ID}


# Listings where ?page= changes what is shown: their canonical URL keeps the page number.
PAGED_VIEWS = {"catalog:shop", "catalog:category"}


def seo(request):
    """{{ site_url }} (SITE_URL, no trailing slash), {{ canonical_url }} and
    {{ default_share_image }} for the <head> of every page (templates/base.html).

    The canonical URL is SITE_URL plus the path, without the query string, so filtered, sorted
    and searched listings point search engines at the plain page; a listing's page 2 onwards
    keeps its ?page=. https://developers.google.com/search/docs/crawling-indexing/canonicalization
    """
    site_url = settings.SITE_URL.rstrip("/")
    canonical = site_url + request.path
    match = getattr(request, "resolver_match", None)
    if match is not None and match.view_name in PAGED_VIEWS:
        page = request.GET.get("page", "")
        if page.isdigit() and int(page) > 1:
            canonical += f"?page={int(page)}"

    def default_share_image():
        # Only worked out if a template asks for it (the admin never does).
        from catalog.seo import share_image_url

        config = getattr(request, "site_config", None) or SiteConfig.get()
        return share_image_url(config)

    return {
        "site_url": site_url,
        "canonical_url": canonical,
        "default_share_image": default_share_image,
    }
