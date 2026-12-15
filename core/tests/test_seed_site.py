import pytest
from django.core.management import call_command

from core.models import Page, SiteConfig

pytestmark = pytest.mark.django_db

POLICY_SLUGS = {"shipping-policy", "refund-policy", "privacy-policy", "terms"}


def test_seed_site_creates_config_and_four_published_pages():
    call_command("seed_site")

    assert SiteConfig.objects.count() == 1
    assert set(Page.objects.values_list("slug", flat=True)) == POLICY_SLUGS
    assert Page.objects.filter(is_published=True).count() == 4
    assert all("REPLACE WITH CLIENT TEXT" in page.body for page in Page.objects.all())


def test_seed_site_is_idempotent_and_keeps_client_edits():
    call_command("seed_site")
    page = Page.objects.get(slug="terms")
    page.body = "<p>Client's own terms.</p>"
    page.save()
    before = {p.slug: (p.body, p.updated_at) for p in Page.objects.all()}

    call_command("seed_site")

    after = {p.slug: (p.body, p.updated_at) for p in Page.objects.all()}
    assert after == before
    assert SiteConfig.objects.count() == 1
