from decimal import Decimal

import pytest

from core.admin import SiteConfigAdmin
from core.models import SiteConfig

pytestmark = pytest.mark.django_db


def test_get_returns_the_same_row_every_time():
    first = SiteConfig.get()
    second = SiteConfig.get()

    assert first.pk == 1
    assert second.pk == 1
    assert SiteConfig.objects.count() == 1


def test_second_save_does_not_create_a_second_row():
    SiteConfig.get()

    SiteConfig(store_name="Another Store").save()

    assert SiteConfig.objects.count() == 1
    assert SiteConfig.get().store_name == "Another Store"


def test_defaults_from_the_plan():
    config = SiteConfig.get()

    assert config.flat_shipping_charge == Decimal("60.00")
    assert config.free_shipping_threshold == Decimal("999.00")
    assert config.cod_enabled is False
    assert config.cod_charge == Decimal("0.00")
    assert config.low_stock_threshold == 5
    assert config.is_store_open is True
    assert config.delivery_estimate_text == "Usually delivered within 3–5 working days."


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("", ""),
        ("+91 98765 43210", "https://wa.me/919876543210"),
        ("98765-43210", "https://wa.me/919876543210"),
        ("919876543210", "https://wa.me/919876543210"),
    ],
)
def test_whatsapp_url_normalises_the_number(number, expected):
    assert SiteConfig(whatsapp_number=number).whatsapp_url == expected


def test_phone_url():
    assert SiteConfig(phone="+91 98765 43210").phone_url == "tel:+919876543210"
    assert SiteConfig(phone="").phone_url == ""


def test_admin_cannot_add_a_second_row_or_delete(rf, admin_user):
    request = rf.get("/manage/core/siteconfig/")
    request.user = admin_user
    model_admin = SiteConfigAdmin(SiteConfig, admin_site=None)

    assert model_admin.has_add_permission(request) is True  # empty table: first row allowed
    SiteConfig.get()
    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_delete_permission(request, SiteConfig.get()) is False


def test_admin_change_page_renders(admin_client):
    SiteConfig.get()

    response = admin_client.get("/manage/core/siteconfig/1/change/")

    assert response.status_code == 200
