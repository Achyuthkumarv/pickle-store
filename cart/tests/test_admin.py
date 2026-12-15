import pytest

from cart.models import Coupon

from .factories import make_cart, make_coupon

pytestmark = pytest.mark.django_db


def coupon_form(**fields):
    return {
        "code": "diwali15",
        "is_active": "on",
        "discount_type": "percent",
        "value": "15",
        "max_discount": "",
        "min_order_amount": "0",
        "valid_from_0": "2026-09-25",
        "valid_from_1": "10:00:00",
        "valid_until_0": "",
        "valid_until_1": "",
        "usage_limit": "",
        **fields,
    }


def test_coupon_admin_pages(admin_client):
    make_coupon("WELCOME10", usage_limit=100, used_count=7)

    changelist = admin_client.get("/manage/cart/coupon/")
    add_page = admin_client.get("/manage/cart/coupon/add/")

    assert changelist.status_code == 200
    assert "WELCOME10" in changelist.content.decode()
    assert add_page.status_code == 200
    assert 'name="used_count"' not in add_page.content.decode()  # counted by orders only


def test_coupons_added_in_admin_are_stored_in_capitals(admin_client):
    response = admin_client.post("/manage/cart/coupon/add/", coupon_form())

    assert response.status_code == 302
    assert Coupon.objects.get().code == "DIWALI15"


def test_admin_refuses_a_duplicate_code_in_other_letters(admin_client):
    make_coupon("DIWALI15")

    response = admin_client.post("/manage/cart/coupon/add/", coupon_form())

    assert response.status_code == 200
    assert "Coupon with this Code already exists." in response.content.decode()
    assert Coupon.objects.count() == 1


def test_admin_refuses_percentages_over_100(admin_client):
    response = admin_client.post("/manage/cart/coupon/add/", coupon_form(value="150"))

    assert "A percentage discount can&#x27;t be more than 100." in response.content.decode()
    assert not Coupon.objects.exists()


def test_cart_admin_lists_carts_read_only(admin_client, admin_user, small, large):
    guest = make_cart(lines=[(small, 2), (large, 1)])
    make_cart(user=admin_user, lines=[(small, 1)])

    changelist = admin_client.get("/manage/cart/cart/").content.decode()
    guests_only = admin_client.get("/manage/cart/cart/?owner=guest").content.decode()
    change = admin_client.get(f"/manage/cart/cart/{guest.pk}/change/")

    assert "Guest" in changelist and "admin@example.com" in changelist
    assert "₹1,097" in changelist and "₹199" in changelist
    assert "admin@example.com" not in guests_only.split('id="result_list"')[1]
    assert change.status_code == 200
    assert 'name="_save"' not in change.content.decode()
    assert "Mango Pickle — 250 g" in change.content.decode()
    assert "₹398" in change.content.decode()
    assert admin_client.get("/manage/cart/cart/add/").status_code == 403
