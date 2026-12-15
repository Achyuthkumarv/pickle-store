"""Money settings can't be negative: the admin refuses them, the database refuses them, and the
totals ignore one that got in anyway (a negative delivery or COD charge would lower every order)."""

from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from cart.services import compute_totals
from core.models import SiteConfig

from .form_data import form_data

pytestmark = pytest.mark.django_db

SETTINGS = "/manage/core/siteconfig/1/change/"


@pytest.mark.parametrize("field", ["flat_shipping_charge", "free_shipping_threshold", "cod_charge"])
def test_the_settings_page_refuses_a_negative_amount(admin_client, field):
    SiteConfig.get()
    data = form_data(admin_client.get(SETTINGS).context["adminform"].form)
    data[field] = "-60"

    response = admin_client.post(SETTINGS, data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors[field] == ["This can't be negative."]
    assert getattr(SiteConfig.get(), field) >= 0


@pytest.mark.parametrize("field", ["flat_shipping_charge", "free_shipping_threshold", "cod_charge"])
def test_the_database_refuses_a_negative_amount(field):
    SiteConfig.get()
    with pytest.raises(IntegrityError), transaction.atomic():
        SiteConfig.objects.filter(pk=1).update(**{field: Decimal("-1.00")})


class Line:
    def __init__(self, amount):
        self.line_total = Decimal(amount)


def test_totals_ignore_a_negative_charge_that_got_in_anyway(caplog):
    config = SiteConfig(
        flat_shipping_charge=Decimal("-60.00"),
        free_shipping_threshold=Decimal("999.00"),
        cod_charge=Decimal("-40.00"),
    )

    totals = compute_totals([Line("199.00")], None, "cod", config)

    assert (totals.shipping, totals.cod_charge) == (Decimal("0.00"), Decimal("0.00"))
    assert totals.total == Decimal("199.00")
    assert "SiteConfig.flat_shipping_charge is negative" in caplog.text
    assert "SiteConfig.cod_charge is negative" in caplog.text
