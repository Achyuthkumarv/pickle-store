"""One account per email whatever its case: stored lower case, looked up case-insensitively, a
case-insensitive unique constraint, and the migration that lowered the existing rows."""

import importlib

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor

from accounts.forms import EMAIL_NOT_PLAIN
from accounts.models import EMAIL_TAKEN

User = get_user_model()

pytestmark = pytest.mark.django_db


def test_every_save_stores_the_email_in_lower_case():
    user = User.objects.create_user("Asha.Rao@Example.COM", "pw")
    assert user.email == "asha.rao@example.com"

    user.email = "  Asha.RAO@Example.com "
    user.save()
    user.refresh_from_db()

    assert user.email == "asha.rao@example.com"


def test_compatibility_letters_are_stored_as_plain_ones():
    # NFKC: fullwidth letters, the long s and the Kelvin sign become a, s and k.
    user = User.objects.create_user("ａſha.Ｋ@example.com", "pw")

    assert user.email == "asha.k@example.com"


def test_create_superuser_lowercases_too():
    assert User.objects.create_superuser("Boss@Example.com", "pw").email == "boss@example.com"


def test_model_clean_lowercases_the_whole_email():
    user = User(email="Mixed@Case.COM")
    user.clean()

    assert user.email == "mixed@case.com"


def test_natural_key_lookup_ignores_case(customer):
    assert User.objects.get_by_natural_key("MEENA@Example.com") == customer
    assert User.objects.with_email("Meena@EXAMPLE.com").get() == customer
    with pytest.raises(User.DoesNotExist):
        User.objects.get_by_natural_key("someone-else@example.com")


def test_authenticate_accepts_the_email_in_any_case(customer):
    assert authenticate(username="Meena@Example.COM", password="pickles-4-all") == customer
    assert authenticate(username="meena@example.com", password="wrong-password") is None


def test_a_second_account_in_another_case_is_refused_by_the_database(customer):
    # Written around save() and the manager, straight into the table.
    with pytest.raises(IntegrityError):
        User.objects.bulk_create([User(email="MEENA@example.com", password="x")])


def add_user(admin_client, email):
    return admin_client.post(
        "/manage/accounts/user/add/",
        {
            "email": email,
            "password1": "a-long-Unique-passphrase-42",
            "password2": "a-long-Unique-passphrase-42",
        },
    )


def test_the_admin_form_reports_a_case_variant_duplicate_once(admin_client, customer):
    response = add_user(admin_client, "Meena@Example.com")

    assert response.status_code == 200
    form = response.context["adminform"].form
    # One problem, one message: the email field's own check, not the unique field and the
    # database constraint as well.
    assert form.errors == {"email": [EMAIL_TAKEN]}
    assert response.content.decode().count(EMAIL_TAKEN.replace("'", "&#x27;")) == 1
    assert User.objects.with_email("MEENA@example.com").count() == 1


def test_the_admin_change_form_refuses_another_accounts_email(admin_client, customer):
    other = User.objects.create_user("ravi@example.com", "pw")
    page = admin_client.get(f"/manage/accounts/user/{other.pk}/change/")
    data = {
        key: value
        for key, value in page.context["adminform"].form.initial.items()
        if value is not None and key not in ("password", "groups", "user_permissions")
    }
    data.update(
        {
            "email": "MEENA@example.com",
            "date_joined_0": other.date_joined.strftime("%d/%m/%Y"),
            "date_joined_1": other.date_joined.strftime("%H:%M:%S"),
            "addresses-TOTAL_FORMS": "0",
            "addresses-INITIAL_FORMS": "0",
        }
    )
    data.pop("date_joined", None)
    data.pop("last_login", None)

    response = admin_client.post(f"/manage/accounts/user/{other.pk}/change/", data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors["email"] == [EMAIL_TAKEN]
    other.refresh_from_db()
    assert other.email == "ravi@example.com"


@pytest.mark.parametrize("email", ["alıce@example.com", "alİce@example.com", "аlice@example.com"])
def test_the_admin_refuses_lookalike_letters(admin_client, email):
    response = add_user(admin_client, email)

    assert response.context["adminform"].form.errors == {"email": [EMAIL_NOT_PLAIN]}
    assert not User.objects.exclude(email="admin@example.com").exists()  # admin_client's own


def test_the_admin_stores_compatibility_letters_as_plain_ones(admin_client):
    add_user(admin_client, "ｓtaff@Example.com")  # a fullwidth s

    assert User.objects.filter(email="staff@example.com").exists()


def test_the_admin_stores_new_users_in_lower_case(admin_client):
    admin_client.post(
        "/manage/accounts/user/add/",
        {
            "email": "New.Staff@Example.com",
            "password1": "a-long-Unique-passphrase-42",
            "password2": "a-long-Unique-passphrase-42",
        },
    )

    assert User.objects.filter(email="new.staff@example.com").exists()


# ---------- The data migration (0003) ----------

LOWERCASE = importlib.import_module("accounts.migrations.0003_lowercase_emails")


class _SchemaEditor:
    connection = connection


def test_the_migration_lowers_existing_mixed_case_emails(customer):
    # How a Phase 1-5 row looked: only the domain lowered.
    User.objects.filter(pk=customer.pk).update(email="Meena.Iyer@example.com")

    from django.apps import apps

    LOWERCASE.lowercase_emails(apps, _SchemaEditor())

    customer.refresh_from_db()
    assert customer.email == "meena.iyer@example.com"


@pytest.mark.django_db(transaction=True)
def test_the_migration_stops_when_two_accounts_differ_only_in_case():
    """Back to before the constraint (0002), two clashing rows, then 0003 must refuse to run."""
    executor = MigrationExecutor(connection)
    before = [("accounts", "0002_address")]
    latest = executor.loader.graph.leaf_nodes()
    old_user = executor.loader.project_state(before).apps.get_model("accounts", "User")
    try:
        executor.migrate(before)
        old_user.objects.create(email="Asha@example.com", password="x")
        old_user.objects.create(email="asha@example.com", password="x")

        executor = MigrationExecutor(connection)
        with pytest.raises(RuntimeError, match="asha@example.com"):
            executor.migrate([("accounts", "0003_lowercase_emails")])
        assert old_user.objects.filter(email="Asha@example.com").exists()  # nothing changed
    finally:
        old_user.objects.all().delete()
        MigrationExecutor(connection).migrate(latest)
