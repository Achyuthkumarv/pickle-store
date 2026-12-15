"""Logging in and out: /account/login/ and /account/logout/, and the header controls."""

import re

import pytest
from django.contrib.messages import get_messages

from accounts.forms import INVALID_LOGIN
from accounts.throttle import (
    LOGIN_EMAIL_LIMIT,
    LOGIN_LIMIT,
    MAX_EMAIL_LENGTH,
    TOO_MANY_LOGINS,
    account_key,
)
from cart.models import Cart
from cart.tests.factories import add, make_cart

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

LOGIN = "/account/login/"
LOGOUT = "/account/logout/"


def log_in(client, email="meena@example.com", password=PASSWORD, ip="127.0.0.1", **fields):
    """POST the login form from the visitor at `ip` (extra form fields: next)."""
    data = {"username": email, "password": password, **fields}
    return client.post(LOGIN, data, REMOTE_ADDR=ip)


def logged_in_as(client):
    return client.session.get("_auth_user_id")


def html(response):
    return response.content.decode().replace("&#x27;", "'")


# ---------- The page ----------


def test_login_page_links_to_reset_and_register_and_is_private(client):
    response = client.get(LOGIN)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'href="/account/password_reset/">Forgot password?</a>' in content
    assert 'href="/account/register/">Create an account</a>' in content
    assert "Continue as guest" not in content
    assert '<meta name="robots" content="noindex">' in content
    assert "no-store" in response["Cache-Control"]
    assert response["X-Robots-Tag"] == "noindex, nofollow"


def test_coming_from_checkout_offers_to_continue_as_guest(client):
    content = client.get(LOGIN, {"next": "/checkout/"}).content.decode()

    assert '<a class="btn btn-outline btn-lg btn-block auth-guest" href="/checkout/">' in content
    assert 'name="next" value="/checkout/"' in content
    assert 'href="/account/register/?next=%2Fcheckout%2F">Create an account</a>' in content


def test_a_foreign_next_is_dropped_from_the_page(client):
    content = client.get(LOGIN, {"next": "https://evil.example/"}).content.decode()

    assert "evil.example" not in content
    assert "Continue as guest" not in content


# ---------- Logging in ----------


def test_logging_in_opens_the_account(client, customer):
    response = log_in(client)

    assert response.status_code == 302 and response["Location"] == "/account/"
    assert logged_in_as(client) == str(customer.pk)


def test_the_email_is_matched_in_any_case(client, customer):
    response = log_in(client, email="  Meena@EXAMPLE.com ")

    assert response.status_code == 302
    assert logged_in_as(client) == str(customer.pk)


def test_superuser_logs_in_with_a_capitalised_email(client, django_user_model):
    admin = django_user_model.objects.create_superuser("admin@example.com", PASSWORD)

    log_in(client, email="Admin@Example.com")

    assert logged_in_as(client) == str(admin.pk)


def test_a_wrong_password_and_an_unknown_email_get_the_same_answer(client, customer):
    wrong = log_in(client, password="not-the-password")
    unknown = log_in(client, email="nobody@example.com")

    assert wrong.status_code == unknown.status_code == 200
    assert INVALID_LOGIN in html(wrong) and INVALID_LOGIN in html(unknown)
    assert logged_in_as(client) is None


@pytest.mark.parametrize(
    "next_url, expected",
    [
        ("/checkout/", "/checkout/"),
        ("/account/orders/", "/account/orders/"),
        ("https://evil.example/", "/account/"),
        ("//evil.example/", "/account/"),
    ],
)
def test_next_is_followed_only_within_the_site(client, customer, next_url, expected):
    response = log_in(client, next=next_url)

    assert response["Location"] == expected


def test_a_signed_in_visitor_is_sent_on(client, customer):
    client.force_login(customer)

    assert client.get(LOGIN)["Location"] == "/account/"
    assert client.get(LOGIN, {"next": "/checkout/"})["Location"] == "/checkout/"


def test_logging_in_merges_the_guest_cart(client, customer, small, large):
    own = make_cart(user=customer, lines=[(large, 1)])
    add(client, small, 2)

    log_in(client)

    assert list(Cart.objects.all()) == [own]
    items = client.get("/cart/").context["items"]
    assert {item.variant.size_label: item.quantity for item in items} == {"1 kg": 1, "250 g": 2}


# ---------- Rate limits ----------


def test_logins_are_limited_per_visitor(client, customer):
    for number in range(LOGIN_LIMIT):
        log_in(client, email=f"guess{number}@example.com", password="guess")

    response = log_in(client)  # even the right password

    assert response.status_code == 429
    assert TOO_MANY_LOGINS in html(response)
    assert INVALID_LOGIN not in html(response)  # the form isn't checked at all
    assert logged_in_as(client) is None
    # Someone else, elsewhere, can still log in.
    assert log_in(client, ip="198.51.100.7").status_code == 302


def test_logins_to_one_email_are_limited_from_any_address(client, customer):
    for number in range(LOGIN_EMAIL_LIMIT):
        log_in(client, password="guess", ip=f"203.0.113.{number + 1}")

    response = log_in(client, email="MEENA@example.com", ip="198.51.100.99")

    assert response.status_code == 429
    assert logged_in_as(client) is None
    # Other accounts are not locked by it.
    assert log_in(client, email="nobody@example.com", ip="198.51.100.99").status_code == 200


def test_the_limit_message_is_the_same_for_accounts_that_do_not_exist(client, customer):
    for _ in range(LOGIN_EMAIL_LIMIT):
        log_in(client, email="nobody@example.com", password="guess")
        log_in(client, password="guess")

    unknown = log_in(client, email="nobody@example.com")
    known = log_in(client)

    assert unknown.status_code == known.status_code == 429
    assert TOO_MANY_LOGINS in html(unknown) and TOO_MANY_LOGINS in html(known)


# ---------- Logging out ----------


def test_logout_by_get_does_nothing(client, customer):
    client.force_login(customer)

    response = client.get(LOGOUT)

    assert response.status_code == 405
    assert logged_in_as(client) == str(customer.pk)


def test_logout_by_post_logs_out_and_goes_home(client, customer):
    client.force_login(customer)

    response = client.post(LOGOUT)

    assert response.status_code == 302 and response["Location"] == "/"
    assert logged_in_as(client) is None
    assert [str(m) for m in get_messages(response.wsgi_request)] == ["You've been logged out."]
    assert client.get("/account/")["Location"] == "/account/login/?next=/account/"


def test_logout_needs_the_csrf_token(customer):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    strict.force_login(customer)

    assert strict.post(LOGOUT).status_code == 403
    assert strict.session.get("_auth_user_id") == str(customer.pk)


# ---------- Header ----------


def test_header_shows_log_in_to_guests(client, config):
    content = client.get("/shop/").content.decode()

    assert '<a class="account-link" href="/account/login/?next=/shop/"' in content
    assert '<span class="account-label">Log in</span>' in content
    assert "data-account-menu" not in content


def test_header_shows_the_account_menu_with_a_post_logout(client, config, customer):
    client.force_login(customer)

    content = client.get("/shop/").content.decode()

    assert '<span class="account-label">Account</span>' in content
    assert 'href="/account/">' in content and "My account" in content
    menu = re.search(r"<details class=\"account-menu\".*?</details>", content, re.S).group(0)
    assert 'method="post" action="/account/logout/"' in menu
    assert 'name="csrfmiddlewaretoken"' in menu
    assert 'href="/account/logout/"' not in content  # never a link


# ---------- One counter per account, whatever the spelling ----------


def test_every_spelling_that_logs_in_as_an_account_shares_its_counter(customer):
    variants = [
        "meena@example.com",
        "MEENA@Example.com",
        " meena@example.com ",
        "ｍeena@example.com",
    ]

    assert {account_key(variant) for variant in variants} == {f"user:{customer.pk}"}


def test_dotted_capital_i_variants_cannot_dodge_the_account_lock(client, django_user_model):
    alice = django_user_model.objects.create_user("alice@example.com", PASSWORD)
    for variant in ["alİce@example.com", "ALİCE@EXAMPLE.COM"]:
        # The premise: the database treats these as alice's address (LOWER('İ') = 'i').
        assert django_user_model.objects.with_email(variant).get() == alice
        assert account_key(variant) == f"user:{alice.pk}"
    for number in range(LOGIN_EMAIL_LIMIT):
        variant = ["alİce@example.com", "ALİCE@EXAMPLE.COM", "alİcE@example.com"][number % 3]
        log_in(client, email=variant, password="guess", ip=f"203.0.113.{number + 1}")

    for variant in ["alice@example.com", "alİce@example.com", "Alice@Example.com"]:
        response = log_in(client, email=variant, ip="198.51.100.77")
        assert response.status_code == 429
        assert TOO_MANY_LOGINS in html(response)
    assert logged_in_as(client) is None


def test_emails_without_an_account_are_counted_case_folded():
    assert account_key("Nobody@Example.com") == account_key("NOBODY@example.COM")
    assert account_key("nobody@example.com").startswith("email:")


# ---------- Cheap refusals ----------


def test_a_throttled_visitor_is_refused_before_the_email_is_read(client, customer, monkeypatch):
    for number in range(LOGIN_LIMIT):
        log_in(client, email=f"guess{number}@example.com", password="guess")

    def must_not_run(*args, **kwargs):
        raise AssertionError("the email was read")

    monkeypatch.setattr("accounts.throttle.account_key", must_not_run)
    monkeypatch.setattr("django.contrib.auth.forms.UsernameField.to_python", must_not_run)

    # The verifier's payload: U+FDFA grows 18-fold under NFKC (2.4 MB in, 250 MB normalised).
    response = log_in(client, email="\ufdfa" * 800_000)

    assert response.status_code == 429
    assert "\ufdfa" * 100 not in response.content.decode()  # not echoed back either


def test_an_email_longer_than_any_account_is_a_wrong_login_unread(client, customer, monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("the email was normalised or looked up")

    monkeypatch.setattr("accounts.throttle.account_key", must_not_run)
    monkeypatch.setattr("django.contrib.auth.forms.UsernameField.to_python", must_not_run)

    response = log_in(client, email="meena@example.com" + " " * MAX_EMAIL_LENGTH)

    assert response.status_code == 200
    assert INVALID_LOGIN in html(response)
    assert logged_in_as(client) is None
    assert 'value="meena@example.com' not in response.content.decode()


def test_the_longest_possible_email_is_still_checked(client, customer):
    response = log_in(client, email="a" * (MAX_EMAIL_LENGTH - 12) + "@example.com")

    assert response.status_code == 200 and INVALID_LOGIN in html(response)


# ---------- next never leads back to the login pages ----------


@pytest.mark.parametrize(
    "next_url",
    [
        "/account/login/",
        "/account/login/?x=1",
        "/account/register/",
        "/account/logout/",
        "/account/password_reset/",
        "/account/reset/done/",
        "/account/addresses/1/default/",
    ],
)
def test_next_pointing_at_an_account_page_of_its_own_falls_back(client, customer, next_url):
    client.force_login(customer)

    response = client.get(LOGIN, {"next": next_url})

    assert response.status_code == 302 and response["Location"] == "/account/"


def test_logging_in_with_next_at_the_login_page_opens_the_account(client, customer):
    response = log_in(client, next="/account/login/")

    assert response["Location"] == "/account/"


# ---------- Page details ----------


def test_the_password_is_hidden_from_error_reports(client, customer):
    response = log_in(client, password="wrong")

    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"


def test_a_wrong_login_is_shown_in_a_focusable_summary(client, customer):
    response = log_in(client, password="wrong")

    content = response.content.decode()
    summary = content.split(
        'class="form-errors error-summary" role="alert" tabindex="-1" data-error-summary>', 1
    )
    assert (
        len(summary) == 2 and INVALID_LOGIN.replace("'", "&#x27;") in summary[1].split("</div>")[0]
    )
    assert "autofocus" not in content  # the summary takes the focus
    assert "data-one-submit" in content


def test_forgot_password_keeps_next(client):
    content = client.get(LOGIN, {"next": "/checkout/"}).content.decode()

    assert 'href="/account/password_reset/?next=%2Fcheckout%2F">Forgot password?</a>' in content
