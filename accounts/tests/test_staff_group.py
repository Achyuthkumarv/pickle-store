"""manage.py setup_staff_group: the "Store staff" group, created or reset idempotently."""

from io import StringIO

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command

from accounts.management.commands.setup_staff_group import GROUP_NAME

pytestmark = pytest.mark.django_db

EXPECTED = {
    "cart.view_coupon",
    "catalog.change_review",
    "catalog.change_variant",
    "catalog.view_category",
    "catalog.view_product",
    "catalog.view_productimage",
    "catalog.view_review",
    "catalog.view_variant",
    "core.change_contactmessage",
    "core.view_contactmessage",
    "notifications.change_whatsappreply",
    "notifications.view_whatsappmessage",
    "notifications.view_whatsappreply",
    "orders.change_order",
    "orders.view_order",
    "orders.view_orderitem",
    "orders.view_orderstatuslog",
}


def run(*args):
    out = StringIO()
    call_command("setup_staff_group", *args, stdout=out)
    return out.getvalue()


def group_permissions():
    group = Group.objects.get(name=GROUP_NAME)
    return {
        f"{perm.content_type.app_label}.{perm.codename}"
        for perm in group.permissions.select_related("content_type")
    }


def test_the_group_gets_exactly_the_staff_permissions():
    output = run()

    assert f'Created the "{GROUP_NAME}" group with {len(EXPECTED)} permissions.' in output
    permissions = group_permissions()
    assert permissions == EXPECTED
    assert "orders.refund_order" not in permissions
    assert not any(name.split(".")[1].startswith("delete_") for name in permissions)


def test_running_it_again_changes_nothing_and_resets_extra_permissions():
    run()
    group = Group.objects.get(name=GROUP_NAME)
    group.permissions.add(Permission.objects.get(codename="refund_order"))

    output = run()

    assert Group.objects.filter(name=GROUP_NAME).count() == 1
    assert group_permissions() == EXPECTED
    assert f'Updated the "{GROUP_NAME}" group' in output


def test_add_gives_an_account_staff_access_in_the_group(django_user_model):
    user = django_user_model.objects.create_user("Helper@Example.com", "pw")

    output = run("--add", "HELPER@example.com")

    user.refresh_from_db()
    assert user.is_staff and not user.is_superuser
    assert list(user.groups.values_list("name", flat=True)) == [GROUP_NAME]
    assert "helper@example.com is now in Store staff." in output
    fresh = django_user_model.objects.get(pk=user.pk)
    assert fresh.has_perm("orders.change_order") and not fresh.has_perm("orders.refund_order")


def test_add_refuses_an_unknown_email():
    with pytest.raises(CommandError, match="No account with the email nobody@example.com."):
        run("--add", "nobody@example.com")
    assert not Group.objects.filter(name=GROUP_NAME).exists()  # nothing half done
