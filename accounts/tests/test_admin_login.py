"""The admin's login page (/manage/login/) has the shop's login limits, on the same counters
(accounts.throttle, StoreAdminSite.login_form)."""

import pytest

from accounts.throttle import LOGIN_EMAIL_LIMIT, LOGIN_LIMIT, TOO_MANY_LOGINS

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

ADMIN_LOGIN = "/manage/login/?next=/manage/"


@pytest.fixture
def owner(django_user_model):
    return django_user_model.objects.create_superuser("owner@example.com", PASSWORD)


def admin_login(client, email="owner@example.com", password=PASSWORD, ip="127.0.0.1"):
    return client.post(ADMIN_LOGIN, {"username": email, "password": password}, REMOTE_ADDR=ip)


def logged_in(client):
    return "_auth_user_id" in client.session


def test_the_owner_logs_in(client, owner):
    response = admin_login(client, email="Owner@Example.com")

    assert response.status_code == 302 and response["Location"] == "/manage/"
    assert logged_in(client)


def test_admin_logins_are_limited_per_visitor(client, owner):
    for number in range(LOGIN_LIMIT):
        admin_login(client, email=f"guess{number}@example.com", password="guess")

    response = admin_login(client)  # the right password

    assert response.status_code == 200
    assert TOO_MANY_LOGINS in response.content.decode()
    assert not logged_in(client)
    assert admin_login(client, ip="198.51.100.3").status_code == 302  # another visitor


def test_admin_logins_are_limited_per_account_from_any_address(client, owner):
    for number in range(15):
        admin_login(client, password=f"wrong-{number}", ip=f"203.0.113.{number + 1}")

    response = admin_login(client, email="OWNER@example.com", ip="198.51.100.4")

    assert TOO_MANY_LOGINS in response.content.decode()
    assert not logged_in(client)


def test_a_lock_on_the_shop_login_also_locks_the_admin_login(client, owner):
    for number in range(LOGIN_EMAIL_LIMIT):
        client.post(
            "/account/login/",
            {"username": "owner@example.com", "password": "nope"},
            REMOTE_ADDR=f"203.0.113.{number + 1}",
        )

    response = admin_login(client, ip="198.51.100.5")

    assert TOO_MANY_LOGINS in response.content.decode()
    assert not logged_in(client)


def test_the_admin_limit_message_is_the_same_for_unknown_accounts(client, owner):
    for _ in range(LOGIN_EMAIL_LIMIT):
        admin_login(client, email="nobody@example.com", password="x", ip="203.0.113.50")
        admin_login(client, password="x", ip="203.0.113.51")

    unknown = admin_login(client, email="nobody@example.com", ip="198.51.100.6")
    known = admin_login(client, ip="198.51.100.7")

    assert TOO_MANY_LOGINS in unknown.content.decode()
    assert TOO_MANY_LOGINS in known.content.decode()


def test_the_admin_login_hides_the_password_from_error_reports(client, owner):
    response = admin_login(client, password="wrong")

    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
