"""Creating an account: /account/register/."""

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages

from accounts.forms import EMAIL_NOT_PLAIN, RegisterForm
from accounts.models import EMAIL_TAKEN
from accounts.views import REGISTER_LIMIT, TOO_MANY_SIGNUPS
from cart.models import Cart
from cart.tests.factories import add

pytestmark = pytest.mark.django_db

User = get_user_model()
REGISTER = "/account/register/"
NEW_PASSWORD = "Mango-season-2026"


def details(**overrides):
    data = {
        "email": "Priya.Nair@Example.com",
        "first_name": "Priya",
        "phone": "+91 98765-43210",
        "password1": NEW_PASSWORD,
        "password2": NEW_PASSWORD,
        "website": "",
    }
    data.update(overrides)
    return data


def logged_in_as(client):
    return client.session.get("_auth_user_id")


def test_the_page_offers_the_form_and_is_private(client):
    response = client.get(REGISTER)

    assert response.status_code == 200
    content = response.content.decode()
    for name in ("email", "first_name", "phone", "password1", "password2"):
        assert f'name="{name}"' in content
    assert '<meta name="robots" content="noindex">' in content
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    assert "no-store" in response["Cache-Control"]
    # The honeypot is off screen and skipped by the keyboard.
    assert 'class="hp-field" aria-hidden="true"' in content
    assert 'href="/account/login/"' in content


def test_registering_creates_the_account_logs_in_and_opens_the_dashboard(client):
    response = client.post(REGISTER, details())

    assert response.status_code == 302 and response["Location"] == "/account/"
    user = User.objects.get()
    assert user.email == "priya.nair@example.com"  # stored in lower case
    assert user.first_name == "Priya"
    assert user.phone == "9876543210"  # checkout's normalisation
    assert user.check_password(NEW_PASSWORD)
    assert logged_in_as(client) == str(user.pk)
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        "Welcome, Priya! Your account is ready."
    ]


def test_the_phone_is_optional_but_checked(client):
    client.post(REGISTER, details(phone=""))
    assert User.objects.get().phone == ""
    client.logout()

    response = client.post(REGISTER, details(email="other@example.com", phone="12345"))
    assert response.status_code == 200
    assert "Enter a 10-digit mobile number" in response.content.decode()


@pytest.mark.parametrize("email", ["meena@example.com", "MEENA@EXAMPLE.COM", " Meena@Example.com "])
def test_an_email_with_an_account_in_any_case_is_refused(client, customer, email):
    response = client.post(REGISTER, details(email=email))

    assert response.status_code == 200
    assert User.objects.count() == 1
    assert logged_in_as(client) is None
    content = response.content.decode()
    assert EMAIL_TAKEN.replace("'", "&#x27;") in content
    # Ways out: log in, or reset the password.
    assert 'href="/account/password_reset/">Reset your password</a>' in content


def test_django_password_rules_apply(client):
    for password, message in [
        ("short1", "This password is too short."),
        ("password123", "This password is too common."),
        ("5820194736", "This password is entirely numeric."),
        ("priya.nair@example", "The password is too similar to the email address."),
    ]:
        response = client.post(REGISTER, details(password1=password, password2=password))
        assert message in response.content.decode(), password
    assert not User.objects.exists()


def test_the_two_passwords_must_match(client):
    response = client.post(REGISTER, details(password2="Mango-season-2027"))

    assert "The two password fields didn’t match." in response.content.decode()
    assert not User.objects.exists()


def test_the_first_name_is_required(client):
    response = client.post(REGISTER, details(first_name=""))

    assert "Please enter your first name." in response.content.decode()


def test_a_filled_honeypot_creates_nothing(client):
    response = client.post(REGISTER, details(website="https://spam.example"))

    assert response.status_code == 302  # looks like a success to the bot
    assert not User.objects.exists()
    assert logged_in_as(client) is None


def test_the_guest_cart_becomes_the_new_customers_cart(client, small, large):
    add(client, small, 2)
    add(client, large, 1)

    client.post(REGISTER, details())

    user = User.objects.get()
    cart = Cart.objects.get()
    assert cart.user == user
    page = client.get("/cart/")
    assert {item.variant.size_label: item.quantity for item in page.context["items"]} == {
        "250 g": 2,
        "1 kg": 1,
    }


@pytest.mark.parametrize(
    "next_url, expected",
    [
        ("/checkout/", "/checkout/"),
        ("/shop/?q=mango", "/shop/?q=mango"),
        ("https://evil.example/steal", "/account/"),
        ("//evil.example/steal", "/account/"),
        ("/\\evil.example", "/account/"),
        ("/cart/\nSet-Cookie: x=1", "/account/"),
    ],
)
def test_next_is_followed_only_within_the_site(client, next_url, expected):
    response = client.post(f"{REGISTER}?next=x", details(next=next_url))

    assert response.status_code == 302
    assert response["Location"] == expected


def test_the_email_link_from_an_order_prefills_the_form(client):
    form = client.get(REGISTER, {"email": "Asha@Example.com"}).context["form"]
    assert form["email"].value() == "asha@example.com"

    for junk in ["not-an-email", "<script>@x", "a" * 300 + "@example.com"]:
        form = client.get(REGISTER, {"email": junk}).context["form"]
        assert not form["email"].value()


def test_signed_in_customers_are_sent_on(client, customer):
    client.force_login(customer)

    assert client.get(REGISTER)["Location"] == "/account/"
    assert client.get(REGISTER, {"next": "/checkout/"})["Location"] == "/checkout/"


def test_sign_ups_are_limited_per_visitor(client):
    for number in range(REGISTER_LIMIT):
        client.post(REGISTER, details(email=f"spam{number}@example.com", password2="x"))

    response = client.post(REGISTER, details())

    assert response.status_code == 429
    assert TOO_MANY_SIGNUPS in response.content.decode()
    assert not User.objects.exists()
    # Another visitor is not affected.
    assert client.post(REGISTER, details(), REMOTE_ADDR="198.51.100.20").status_code == 302


def test_password_rule_errors_sit_under_the_first_password_box():
    from accounts.forms import RegisterForm

    form = RegisterForm(details(password1="12345678", password2="12345678"))

    assert not form.is_valid()
    assert "This password is too common." in form.errors["password1"]
    assert "password2" not in form.errors


# ---------- Lookalike letters ----------


@pytest.mark.parametrize(
    "email",
    [
        "alıce@example.com",  # dotless i
        "alİce@example.com",  # dotted capital I
        "аlice@example.com",  # Cyrillic a
        "alice@exаmple.com",  # Cyrillic a in the domain
    ],
)
def test_emails_with_lookalike_letters_are_refused_kindly(client, email):
    response = client.post(REGISTER, details(email=email))

    assert response.status_code == 200
    assert response.context["form"].errors["email"] == [EMAIL_NOT_PLAIN]
    assert not User.objects.exists()


def test_compatibility_letters_become_plain_ones(client, customer):
    # NFKC: the long s is an s, so this is meena's address: the neutral "taken" message.
    response = client.post(REGISTER, details(email="meena@example.coｍ"))  # fullwidth m
    assert response.context["form"].errors["email"] == [EMAIL_TAKEN]

    client.post(REGISTER, details(email="ſunita@Example.com"))
    assert User.objects.filter(email="sunita@example.com").exists()


# ---------- Two sign-ups for one email at once ----------


def test_a_sign_up_that_loses_a_race_gets_the_neutral_message(client, monkeypatch):
    """Another request creates the account between the form's check and the save."""
    check = RegisterForm.clean_email

    def check_then_lose_the_race(form):
        email = check(form)
        User.objects.create_user(email.upper(), "Someone-elses-2026")
        return email

    monkeypatch.setattr(RegisterForm, "clean_email", check_then_lose_the_race)

    response = client.post(REGISTER, details())

    assert response.status_code == 200
    assert response.context["form"].errors["email"] == [EMAIL_TAKEN]
    assert response.context["email_taken"]  # with the Log in and Reset links
    assert "_auth_user_id" not in client.session
    assert User.objects.count() == 1


def test_a_save_that_loses_the_race_gets_the_neutral_message(client, monkeypatch):
    """The other account is created after this form was validated: the insert itself fails
    (IntegrityError), which the view turns into the same answer."""
    post_clean = RegisterForm._post_clean

    def validated_then_beaten(form):
        post_clean(form)
        if not form.errors:
            User.objects.create_user(form.cleaned_data["email"], "Someone-elses-2026")

    monkeypatch.setattr(RegisterForm, "_post_clean", validated_then_beaten)

    response = client.post(REGISTER, details())

    assert response.status_code == 200
    assert response.context["form"].errors == {"email": [EMAIL_TAKEN]}
    assert "_auth_user_id" not in client.session
    assert User.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_simultaneous_sign_ups_for_one_email_never_fail(monkeypatch):
    """Real threads and connections: both requests pass the form's check before either saves
    (a barrier holds them there), so one insert must lose to the unique index."""
    import threading

    from django.db import connection
    from django.test import Client

    check = RegisterForm.clean_email
    both_checked = threading.Barrier(2, timeout=10)

    def check_and_wait(form):
        email = check(form)
        both_checked.wait()
        return email

    monkeypatch.setattr(RegisterForm, "clean_email", check_and_wait)
    results = [None, None]

    def sign_up(slot):
        try:
            email = "Race@Example.com" if slot else "race@example.com"
            results[slot] = Client().post(
                REGISTER, details(email=email), REMOTE_ADDR=f"198.51.100.{slot + 1}"
            )
        finally:
            connection.close()

    threads = [threading.Thread(target=sign_up, args=(slot,)) for slot in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = sorted(response.status_code for response in results)
    assert statuses == [200, 302]  # one account made, one refused; never a 500
    refused = next(response for response in results if response.status_code == 200)
    assert refused.context["form"].errors["email"] == [EMAIL_TAKEN]
    assert User.objects.filter(email="race@example.com").count() == 1


# ---------- Error reports, the error summary, one submit ----------


def test_passwords_are_hidden_from_error_reports(client):
    response = client.post(REGISTER, details(password2="different"))

    assert response.wsgi_request.sensitive_post_parameters == ("password1", "password2")


def test_mistakes_are_listed_in_a_focusable_summary(client):
    response = client.post(REGISTER, details(email="not-an-email", first_name=""))

    content = response.content.decode()
    assert 'class="form-errors error-summary" role="alert" tabindex="-1" data-error-summary' in (
        content
    )
    assert "Please check these details:" in content
    assert '<li><a href="#id_email">Enter a valid email address' in content
    assert '<li><a href="#id_first_name">Please enter your first name.</a></li>' in content
    # The summary takes the focus, not the email field.
    assert "autofocus" not in content


def test_a_new_form_starts_in_the_email_field_and_sends_once(client):
    content = client.get(REGISTER).content.decode()

    assert "data-error-summary" not in content
    assert 'name="email"' in content and "autofocus" in content
    assert "data-one-submit" in content


def test_the_limit_message_is_in_the_summary(client):
    for number in range(REGISTER_LIMIT):
        client.post(REGISTER, details(email=f"spam{number}@example.com", password2="x"))

    content = client.post(REGISTER, details()).content.decode()

    summary = content.split("data-error-summary", 1)[1].split("</div>", 1)[0]
    assert TOO_MANY_SIGNUPS in summary
