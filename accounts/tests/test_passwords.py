"""Forgotten passwords (Django's reset views, our templates and emails) and changing a password."""

import re

import pytest
from django.contrib.auth import get_user_model

from accounts.views import RESET_LIMIT, TOO_MANY_RESETS

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

User = get_user_model()
RESET = "/account/password_reset/"
NEW_PASSWORD = "Lime-and-chilli-77"
LINK = re.compile(r"(https?://[^/\s]+)(/account/reset/[^/\s]+/[^/\s]+/)")


def ask_for_reset(client, email="meena@example.com", **extra):
    return client.post(RESET, {"email": email}, **extra)


def reset_link(message):
    return LINK.search(message.body)


def html_part(message):
    (html, mimetype) = message.alternatives[0]
    assert mimetype == "text/html"
    return html


def test_the_form_page(client):
    response = client.get(RESET)

    assert response.status_code == 200
    content = response.content.decode()
    assert "Forgot your password?" in content and 'name="email"' in content
    assert response["X-Robots-Tag"] == "noindex, nofollow"


def test_a_reset_sends_one_email_with_text_and_html_links(client, customer, mailoutbox, config):
    response = ask_for_reset(client)

    assert response.status_code == 302 and response["Location"] == "/account/password_reset/done/"
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.to == ["meena@example.com"]
    assert message.subject == "Reset your Amma's Pickles password"
    assert "Hello Meena," in message.body
    link = reset_link(message)
    assert link.group(1) == "https://pickles.example"  # settings.SITE_URL, not the request host
    html = html_part(message)
    assert f'href="{link.group(0)}"' in html
    assert "Choose a new password" in html and "Amma&#x27;s Pickles" in html
    assert "expires in 3 days" in message.body


def test_links_follow_site_url_in_development_too(client, customer, mailoutbox, settings):
    settings.SITE_URL = "http://localhost:8000"

    ask_for_reset(client, HTTP_HOST="127.0.0.1")

    assert reset_link(mailoutbox[0]).group(1) == "http://localhost:8000"


def test_the_email_may_be_typed_in_any_case(client, customer, mailoutbox):
    ask_for_reset(client, email="MEENA@Example.COM")

    assert [message.to for message in mailoutbox] == [["meena@example.com"]]


def test_an_unknown_email_gets_the_same_page_and_no_email(client, customer, mailoutbox):
    known = ask_for_reset(client)
    unknown = ask_for_reset(client, email="nobody@example.com")

    assert known["Location"] == unknown["Location"] == "/account/password_reset/done/"
    assert len(mailoutbox) == 1
    done = client.get(unknown["Location"]).content.decode()
    assert "If the address you entered belongs to an account" in done


def test_the_link_sets_a_new_password_once(client, customer, mailoutbox):
    ask_for_reset(client)
    path = reset_link(mailoutbox[0]).group(2)

    # The token moves into the session and the address loses it (no Referer leaks).
    response = client.get(path)
    assert response.status_code == 302
    set_password = response["Location"]
    assert set_password.endswith("/set-password/")
    page = client.get(set_password)
    assert page.status_code == 200 and "Choose a new password" in page.content.decode()

    done = client.post(set_password, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})

    assert done["Location"] == "/account/reset/done/"
    customer.refresh_from_db()
    assert customer.check_password(NEW_PASSWORD)
    assert "Log in" in client.get(done["Location"]).content.decode()
    # Logging in works with the new password, not the old one.
    client.post("/account/login/", {"username": "meena@example.com", "password": PASSWORD})
    assert "_auth_user_id" not in client.session
    client.post("/account/login/", {"username": "meena@example.com", "password": NEW_PASSWORD})
    assert client.session["_auth_user_id"] == str(customer.pk)
    # The same link again: expired.
    client.post("/account/logout/")
    again = client.get(path)
    assert again.status_code == 200 and "This link has expired" in again.content.decode()


def test_the_new_password_must_pass_the_password_rules(client, customer, mailoutbox):
    ask_for_reset(client)
    set_password = client.get(reset_link(mailoutbox[0]).group(2))["Location"]

    response = client.post(set_password, {"new_password1": "12345678", "new_password2": "12345678"})

    assert response.status_code == 200
    assert "This password is too common." in response.content.decode()


def test_a_made_up_link_says_it_has_expired(client, customer):
    response = client.get("/account/reset/MQ/made-up-token/")

    assert response.status_code == 200
    assert "This link has expired" in response.content.decode()


def test_inactive_accounts_get_no_email(client, customer, mailoutbox):
    customer.is_active = False
    customer.save()

    ask_for_reset(client)

    assert mailoutbox == []


def test_reset_requests_are_limited_per_visitor(client, customer, mailoutbox):
    for _ in range(RESET_LIMIT):
        ask_for_reset(client, email="nobody@example.com")

    response = ask_for_reset(client)

    assert response.status_code == 429
    assert TOO_MANY_RESETS in response.content.decode()
    assert mailoutbox == []


# ---------- Changing the password while logged in ----------

CHANGE = "/account/password_change/"


def test_changing_the_password_needs_login(client):
    response = client.get(CHANGE)

    assert response.status_code == 302
    assert response["Location"] == f"/account/login/?next={CHANGE}"


def test_changing_the_password(client, customer):
    client.force_login(customer)

    wrong = client.post(
        CHANGE,
        {"old_password": "not-it", "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
    )
    assert "Your old password was entered incorrectly" in wrong.content.decode()

    response = client.post(
        CHANGE,
        {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
    )

    assert response["Location"] == "/account/password_change/done/"
    customer.refresh_from_db()
    assert customer.check_password(NEW_PASSWORD)
    # Still logged in here (update_session_auth_hash).
    done = client.get(response["Location"])
    assert done.status_code == 200 and "Your password has been changed." in done.content.decode()


def test_the_admin_keeps_its_own_change_password_page(admin_client):
    """The store's page is accounts/password_change_form.html, so the admin's template name
    (registration/password_change_form.html) still gives the admin page."""
    content = admin_client.get("/manage/password_change/").content.decode()

    assert "Pickle Store admin" in content
    assert "account-nav" not in content


def test_rule_errors_sit_under_the_new_password_box(customer):
    from accounts.forms import PasswordChangeForm, SetPasswordForm

    reset = SetPasswordForm(customer, {"new_password1": "12345678", "new_password2": "12345678"})
    change = PasswordChangeForm(
        customer,
        {"old_password": PASSWORD, "new_password1": "12345678", "new_password2": "12345678"},
    )

    for form in (reset, change):
        assert not form.is_valid()
        assert "This password is too common." in form.errors["new_password1"]
        assert "new_password2" not in form.errors


# ---------- Fix round: next through the reset pages, hidden passwords ----------


def test_next_is_kept_through_the_reset_request(client, customer, mailoutbox):
    page = client.get(RESET, {"next": "/checkout/"}).content.decode()
    assert 'name="next" value="/checkout/"' in page
    assert 'href="/account/login/?next=%2Fcheckout%2F">Log in</a>' in page

    response = client.post(RESET, {"email": "meena@example.com", "next": "/checkout/"})

    assert response["Location"] == "/account/password_reset/done/?next=%2Fcheckout%2F"
    done = client.get(response["Location"]).content.decode()
    assert 'href="/account/login/?next=%2Fcheckout%2F">Back to log in</a>' in done
    assert 'href="/account/password_reset/?next=%2Fcheckout%2F">send the link again</a>' in done


def test_a_foreign_next_is_dropped_from_the_reset_pages(client, customer):
    response = client.post(RESET, {"email": "meena@example.com", "next": "https://evil.example/"})

    assert response["Location"] == "/account/password_reset/done/"


def test_new_passwords_are_hidden_from_error_reports(client, customer, mailoutbox):
    ask_for_reset(client)
    set_password = client.get(reset_link(mailoutbox[0]).group(2))["Location"]
    reset = client.post(set_password, {"new_password1": "x", "new_password2": "y"})
    client.force_login(customer)
    change = client.post(CHANGE, {"old_password": "x", "new_password1": "y", "new_password2": "z"})

    assert reset.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert change.wsgi_request.sensitive_post_parameters == "__ALL__"


def test_reset_request_mistakes_are_in_a_focusable_summary(client):
    content = client.post(RESET, {"email": "not an email"}).content.decode()

    assert "data-error-summary" in content and '<li><a href="#id_email">' in content
    assert "autofocus" not in content


def test_lookalike_letters_get_the_plain_letters_message_on_reset(client):
    from accounts.forms import EMAIL_NOT_PLAIN

    response = client.post(RESET, {"email": "meenа@example.com"})  # Cyrillic a

    assert response.context["form"].errors["email"] == [EMAIL_NOT_PLAIN]
