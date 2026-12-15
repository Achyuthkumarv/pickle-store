"""Stock and prices edited in the admin while sales change the same rows (core.admin_forms)."""

from decimal import Decimal

import pytest

from catalog.models import Variant
from core.tests.form_data import change_page_data, changelist_data, row_prefix
from orders.tests.conftest import config  # noqa: F401 (the fixture)
from orders.tests.factories import order_for

# COD on and emails set up, so order_for() can place orders in these tests.
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("config")]

LIST = "/manage/catalog/variant/"


def stock(variant):
    variant.refresh_from_db()
    return variant.stock


@pytest.fixture
def sizes(db):
    from catalog.tests.factories import make_product, make_variant

    product = make_product("Mango Pickle", price=None)
    small = make_variant(product, size_label="250 g", price="199.00", stock=10)
    medium = make_variant(product, size_label="500 g", price="379.00", stock=5, weight_grams=500)
    return product, small, medium


def test_saving_the_list_never_writes_back_stock_sold_meanwhile(admin_client, sizes):
    _, small, medium = sizes
    page = admin_client.get(LIST)
    data = changelist_data(page)
    formset = page.context["cl"].formset
    order_for([(small, 3)])  # a customer buys 3 jars while the list is open: 10 -> 7
    data[f"{row_prefix(formset, medium.pk)}-price"] = "389.00"  # the owner edits another row

    response = admin_client.post(LIST, data)

    assert response.status_code == 302
    medium.refresh_from_db()
    assert medium.price == Decimal("389.00") and medium.stock == 5
    assert stock(small) == 7  # not reverted to the 10 on the page


def test_the_list_hides_the_value_each_field_had_next_to_its_input(admin_client, sizes):
    _, small, _ = sizes

    page = admin_client.get(LIST)

    prefix = row_prefix(page.context["cl"].formset, small.pk)
    content = page.content.decode()
    assert f'name="{prefix}-stock_seen" value="10"' in content
    assert f'name="{prefix}-price_seen" value="199.00"' in content
    assert f'name="{prefix}-is_active_seen" value="True"' in content


def test_changing_stock_that_changed_meanwhile_is_sent_back_for_review(admin_client, sizes):
    _, small, medium = sizes
    page = admin_client.get(LIST)
    data = changelist_data(page)
    formset = page.context["cl"].formset
    small_row, medium_row = row_prefix(formset, small.pk), row_prefix(formset, medium.pk)
    order_for([(small, 3)])  # 10 -> 7 while the owner counts jars
    order_for([(medium, 1)])  # 5 -> 4 in a row the owner doesn't touch
    data[f"{small_row}-stock"] = "25"  # the owner made 15 more jars: "10 + 15"
    data[f"{medium_row}-price"] = "389.00"

    response = admin_client.post(LIST, data)

    assert response.status_code == 200  # nothing saved, the page comes back
    errors = response.context["cl"].formset.forms
    small_form = next(form for form in errors if form.instance.pk == small.pk)
    assert small_form.errors["stock"] == [
        "Stock changed to 7 since you opened this page — please review."
    ]
    assert stock(small) == 7
    medium.refresh_from_db()
    assert medium.price == Decimal("379.00")  # the whole list waits for the review
    content = response.content.decode()
    assert f'name="{small_row}-stock_seen" value="7"' in content  # saving again means "use 25"
    assert f'name="{medium_row}-stock" value="4"' in content  # untouched rows show today's value
    assert f'name="{medium_row}-stock_seen" value="4"' in content

    # The owner checks and saves again: 25 now replaces the 7 knowingly; nothing else moves.
    again = changelist_data(response)
    response = admin_client.post(LIST, again)

    assert response.status_code == 302
    assert stock(small) == 25
    medium.refresh_from_db()
    assert (medium.price, medium.stock) == (Decimal("389.00"), 4)


def test_typing_the_value_that_is_there_now_is_not_a_conflict(admin_client, sizes):
    _, small, _ = sizes
    page = admin_client.get(LIST)
    data = changelist_data(page)
    order_for([(small, 3)])  # 10 -> 7
    data[f"{row_prefix(page.context['cl'].formset, small.pk)}-stock"] = "7"

    response = admin_client.post(LIST, data)

    assert response.status_code == 302 and stock(small) == 7


def test_saving_the_product_page_never_writes_back_stock_sold_meanwhile(admin_client, sizes):
    product, small, medium = sizes
    url = f"/manage/catalog/product/{product.pk}/change/"
    data = change_page_data(admin_client.get(url))
    order_for([(small, 2)])  # 10 -> 8 while the product page is open
    data["short_description"] = "Now with more garlic."

    response = admin_client.post(url, data)

    assert response.status_code == 302, response.context["adminform"].form.errors
    product.refresh_from_db()
    assert product.short_description == "Now with more garlic."
    assert stock(small) == 8
    assert stock(medium) == 5


def test_a_stock_change_on_the_product_page_that_clashes_is_sent_back(admin_client, sizes):
    product, small, _ = sizes
    url = f"/manage/catalog/product/{product.pk}/change/"
    page = admin_client.get(url)
    data = change_page_data(page)
    [sizes_formset] = [
        inline.formset
        for inline in page.context["inline_admin_formsets"]
        if inline.formset.prefix == "variants"
    ]
    prefix = row_prefix(sizes_formset, small.pk)
    order_for([(small, 2)])  # 10 -> 8
    data[f"{prefix}-stock"] = "30"

    response = admin_client.post(url, data)

    assert response.status_code == 200
    assert "Stock changed to 8 since you opened this page — please review." in (
        response.content.decode()
    )
    assert stock(small) == 8
    response = admin_client.post(url, change_page_data(response))
    assert response.status_code == 302 and stock(small) == 30


def test_the_size_page_checks_its_own_row(admin_client, sizes):
    _, small, _ = sizes
    url = f"/manage/catalog/variant/{small.pk}/change/"
    data = change_page_data(admin_client.get(url))
    Variant.objects.filter(pk=small.pk).update(price=Decimal("209.00"))  # someone else, meanwhile
    data["price"] = "189.00"

    response = admin_client.post(url, data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors["price"] == [
        "Price changed to ₹209 since you opened this page — please review."
    ]
    small.refresh_from_db()
    assert small.price == Decimal("209.00")


def test_only_the_changed_fields_are_written(admin_client, sizes):
    _, small, medium = sizes
    page = admin_client.get(LIST)
    data = changelist_data(page)
    data[f"{row_prefix(page.context['cl'].formset, medium.pk)}-price"] = "389.00"
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as queries:
        admin_client.post(LIST, data)

    updates = [q["sql"] for q in queries.captured_queries if q["sql"].startswith("UPDATE")]
    variant_updates = [sql for sql in updates if '"catalog_variant"' in sql]
    assert len(variant_updates) == 1
    assert 'SET "price" = ' in variant_updates[0] and '"stock"' not in variant_updates[0]
    assert stock(small) == 10
