from decimal import Decimal

import pytest

from catalog.tests.factories import make_product, make_variant
from core.models import SiteConfig


@pytest.fixture(autouse=True)
def _temporary_media_root(settings, tmp_path):
    """Product photos made by the tests go to a temporary folder, never the project's media/."""
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture
def config(db):
    """The store settings the plan assumes: ₹60 delivery, free from ₹999, COD charge ₹40."""
    site = SiteConfig.get()
    site.flat_shipping_charge = Decimal("60.00")
    site.free_shipping_threshold = Decimal("999.00")
    site.cod_enabled = True
    site.cod_charge = Decimal("40.00")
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
