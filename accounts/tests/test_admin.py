import pytest
from django.contrib.auth import get_user_model

pytestmark = pytest.mark.django_db

User = get_user_model()


def test_user_changelist_and_change_pages_render(admin_client, admin_user):
    assert admin_client.get("/manage/accounts/user/").status_code == 200
    assert admin_client.get(f"/manage/accounts/user/{admin_user.pk}/change/").status_code == 200


def test_admin_can_add_a_user_with_email_and_password(admin_client):
    response = admin_client.get("/manage/accounts/user/add/")
    assert response.status_code == 200
    assert 'name="username"' not in response.content.decode()

    response = admin_client.post(
        "/manage/accounts/user/add/",
        {
            "email": "staff@example.com",
            "password1": "a-long-Unique-passphrase-42",
            "password2": "a-long-Unique-passphrase-42",
        },
    )

    assert response.status_code == 302
    user = User.objects.get(email="staff@example.com")
    assert user.check_password("a-long-Unique-passphrase-42")


def test_user_search_by_phone(admin_client):
    User.objects.create_user("buyer@example.com", "pw", phone="9876543210")

    response = admin_client.get("/manage/accounts/user/", {"q": "9876543210"})

    assert "buyer@example.com" in response.content.decode()


def test_admin_password_change_page_renders(admin_client, admin_user):
    response = admin_client.get(f"/manage/accounts/user/{admin_user.pk}/password/")

    assert response.status_code == 200


def test_users_list_counts_orders_placed_while_logged_in(admin_client, django_user_model):
    from orders.tests.factories import make_order

    buyer = django_user_model.objects.create_user("buyer@example.com", "pw")
    make_order(user=buyer)
    make_order(user=buyer)
    make_order(email="buyer@example.com")  # a guest order with the same email doesn't count

    changelist = admin_client.get("/manage/accounts/user/")
    row = next(r for r in changelist.context["cl"].result_list if r.pk == buyer.pk)
    assert row.order_count == 2

    change = admin_client.get(f"/manage/accounts/user/{buyer.pk}/change/").content.decode()
    link = f"/manage/orders/order/?user__id__exact={buyer.pk}"
    assert f'<a href="{link}">2 orders</a>' in change
    orders = admin_client.get(link)
    assert orders.status_code == 200
    assert orders.context["cl"].result_count == 2


def test_admin_lists_show_phones_in_the_shop_format(admin_client, django_user_model):
    from accounts.models import Address
    from core.models import ContactMessage

    buyer = django_user_model.objects.create_user("buyer@example.com", "pw", phone="9876543210")
    Address.objects.create(
        user=buyer,
        full_name="Buyer",
        phone="9123456789",
        line1="1 Main Road",
        city="Pune",
        state="MH",
        pincode="411001",
        is_default=True,
    )
    message = ContactMessage.objects.create(
        name="Asha", email="asha@example.com", phone="98765 00001", message="Hello"
    )

    assert "+91 98765 43210" in admin_client.get("/manage/accounts/user/").content.decode()
    assert "+91 91234 56789" in admin_client.get("/manage/accounts/address/").content.decode()
    contact = admin_client.get(f"/manage/core/contactmessage/{message.pk}/change/")
    assert "+91 98765 00001" in contact.content.decode()
    assert "+91 98765 00001" in admin_client.get("/manage/core/contactmessage/").content.decode()
