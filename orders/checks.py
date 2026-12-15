"""Deployment check: links in order emails are built from settings.SITE_URL.

Runs only with `manage.py check --deploy` (Phase 9 and 10 run it with the production settings).
System checks: https://docs.djangoproject.com/en/5.2/topics/checks/
"""

from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def check_site_url(app_configs, **kwargs):
    site_url = getattr(settings, "SITE_URL", "")
    if site_url.startswith("https://") and "localhost" not in site_url:
        return []
    return [
        Warning(
            f"SITE_URL is {site_url!r}: order emails would link customers there.",
            hint="Set SITE_URL to the public https:// address of the shop, e.g. https://example.com.",
            id="orders.W001",
        )
    ]
