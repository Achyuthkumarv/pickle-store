from decimal import Decimal
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command

from catalog.tests.factories import make_product, make_variant
from core.models import SiteConfig


@pytest.fixture(autouse=True)
def _temporary_media_root(settings, tmp_path):
    """Product photos made by the tests go to a temporary folder, never the project's media/."""
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture(autouse=True)
def _site_url(settings):
    settings.SITE_URL = "https://pickles.example"


@pytest.fixture(autouse=True)
def _empty_cache():
    """The /track/ rate limit counts in the cache; every test starts with a clean count."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def config(db):
    """₹60 delivery, free from ₹999, Cash on Delivery on with a ₹40 charge, emails set up."""
    site = SiteConfig.get()
    site.store_name = "Amma's Pickles"
    site.flat_shipping_charge = Decimal("60.00")
    site.free_shipping_threshold = Decimal("999.00")
    site.cod_enabled = True
    site.cod_charge = Decimal("40.00")
    site.support_email = "support@example.com"
    site.order_alert_email = "owner@example.com"
    site.save()
    return site


@pytest.fixture
def mango(db):
    """Mango Pickle in three sizes: 250 g ₹199 (10 jars), 500 g ₹379 (5), 1 kg ₹699 (3)."""
    product = make_product("Mango Pickle", price=None)
    make_variant(product, size_label="250 g", price="199.00", stock=10)
    make_variant(product, size_label="500 g", price="379.00", stock=5, weight_grams=500)
    make_variant(product, size_label="1 kg", price="699.00", stock=3, weight_grams=1000)
    return product


@pytest.fixture
def small(mango):
    return mango.variants.get(size_label="250 g")


@pytest.fixture
def medium(mango):
    return mango.variants.get(size_label="500 g")


@pytest.fixture
def large(mango):
    return mango.variants.get(size_label="1 kg")


@pytest.fixture
def customer(django_user_model):
    return django_user_model.objects.create_user(
        email="meena@example.com",
        password="pickles-4-all",
        first_name="Meena",
        last_name="Iyer",
        phone="+91 91234 56789",
    )


@pytest.fixture
def staff_user(django_user_model):
    """A member of the "Store staff" group (accounts setup_staff_group): orders, stock, messages
    and reviews; no refunds, no deleting, no users or store settings."""
    user = django_user_model.objects.create_user("staff@example.com", "staff-pass-4-tests")
    call_command("setup_staff_group", "--add", user.email, stdout=StringIO())
    return django_user_model.objects.get(pk=user.pk)  # a fresh copy: no cached permissions


@pytest.fixture
def staff_client(client, staff_user):
    client.force_login(staff_user)
    return client
