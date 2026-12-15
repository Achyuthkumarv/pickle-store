from io import StringIO

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist
from django.core.management import call_command
from django.db import IntegrityError

pytestmark = pytest.mark.django_db

User = get_user_model()


def test_auth_user_model_is_the_custom_user():
    assert settings.AUTH_USER_MODEL == "accounts.User"
    assert User._meta.label == "accounts.User"


def test_create_user_lowercases_the_whole_email():
    # Phase 6: one identity whatever the case (Phases 1-5 lowered only the domain).
    user = User.objects.create_user("Foo@Example.COM", "pw")

    assert user.email == "foo@example.com"
    assert user.check_password("pw")
    assert user.is_staff is False
    assert user.is_superuser is False


def test_create_user_requires_an_email():
    with pytest.raises(ValueError):
        User.objects.create_user("", "pw")


def test_create_superuser_sets_staff_and_superuser_flags():
    user = User.objects.create_superuser("boss@example.com", "pw")

    assert user.is_staff is True
    assert user.is_superuser is True


def test_create_superuser_rejects_is_staff_false():
    with pytest.raises(ValueError):
        User.objects.create_superuser("boss@example.com", "pw", is_staff=False)


def test_email_is_the_login_field_and_username_is_gone():
    assert User.USERNAME_FIELD == "email"
    # createsuperuser prompts for USERNAME_FIELD, then REQUIRED_FIELDS, then the password.
    assert User.REQUIRED_FIELDS == []
    with pytest.raises(FieldDoesNotExist):
        User._meta.get_field("username")


def test_email_is_unique():
    User.objects.create_user("same@example.com", "pw")

    with pytest.raises(IntegrityError):
        User.objects.create_user("same@example.com", "pw")


def test_phone_is_optional():
    user = User.objects.create_user("p@example.com", "pw")

    assert user.phone == ""
    assert str(user) == "p@example.com"


class _MockTTY:
    def isatty(self):
        return True


def test_createsuperuser_prompts_for_email_and_password_only(monkeypatch):
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return "owner@example.com"

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "a-long-Unique-passphrase-42")

    call_command("createsuperuser", interactive=True, stdin=_MockTTY(), stdout=StringIO())

    assert prompts == ["Email address: "]
    user = User.objects.get(email="owner@example.com")
    assert user.is_superuser and user.check_password("a-long-Unique-passphrase-42")


def test_createsuperuser_noinput_reads_environment(monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERUSER_EMAIL", "ops@example.com")
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "another-Long-passphrase-7")

    call_command("createsuperuser", interactive=False, stdout=StringIO())

    user = User.objects.get(email="ops@example.com")
    assert user.is_superuser and user.check_password("another-Long-passphrase-7")
