"""Create or reset the "Store staff" group: `python manage.py setup_staff_group [--add EMAIL ...]`.

Store staff run the daily work in the admin: they see and move orders along (processing, shipped,
delivered, cash collected, cancelled), edit stock and prices, answer contact messages and moderate
reviews. They can't refund (orders.refund_order), delete orders, manage users or change the store
settings. Running the command again resets the group to exactly these permissions (idempotent).
--add EMAIL gives an existing account staff access (is_staff, needed to log in to /manage/) and
puts it in the group. Superusers keep every permission regardless.
Permissions and groups: https://docs.djangoproject.com/en/5.2/topics/auth/default/#permissions-and-authorization
Management commands: https://docs.djangoproject.com/en/5.2/howto/custom-management-commands/
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

GROUP_NAME = "Store staff"

# "app_label.model": the actions allowed on it. No "delete" anywhere, no "add" on orders, and
# nothing on accounts, SiteConfig, payments or refunds.
STAFF_PERMISSIONS = {
    "orders.order": ["view", "change"],
    "orders.orderitem": ["view"],  # the items table on the order page
    "orders.orderstatuslog": ["view"],  # the history table on the order page
    "catalog.variant": ["view", "change"],  # stock and prices
    "catalog.product": ["view"],
    "catalog.productimage": ["view"],
    "catalog.category": ["view"],
    "catalog.review": ["view", "change"],
    "core.contactmessage": ["view", "change"],
    # WhatsApp: customers' messages (read, mark read) and the log of updates sent (read-only).
    "notifications.whatsappreply": ["view", "change"],
    "notifications.whatsappmessage": ["view"],
    "cart.coupon": ["view"],
}


def staff_permissions():
    """The Permission rows for STAFF_PERMISSIONS. Raises CommandError if one is missing (the
    migrations haven't run)."""
    wanted = {
        (label.split(".")[0], f"{action}_{label.split('.')[1]}")
        for label, actions in STAFF_PERMISSIONS.items()
        for action in actions
    }
    found = {
        (perm.content_type.app_label, perm.codename): perm
        for perm in Permission.objects.select_related("content_type").filter(
            codename__in=[codename for _, codename in wanted]
        )
    }
    missing = sorted(f"{app}.{codename}" for app, codename in wanted - set(found))
    if missing:
        raise CommandError(f"Permissions not found (run migrate first): {', '.join(missing)}")
    return [found[key] for key in sorted(wanted)]


class Command(BaseCommand):
    help = 'Create or reset the "Store staff" group (orders, stock, messages, reviews; no refunds).'

    def add_arguments(self, parser):
        parser.add_argument(
            "--add",
            action="append",
            default=[],
            metavar="EMAIL",
            help="Also give this existing account staff access and put it in the group.",
        )

    def handle(self, *args, **options):
        User = get_user_model()
        with transaction.atomic():
            group, created = Group.objects.get_or_create(name=GROUP_NAME)
            permissions = staff_permissions()
            group.permissions.set(permissions)
            for email in options["add"]:
                user = User.objects.with_email(email).first()
                if user is None:
                    raise CommandError(f"No account with the email {email}.")
                if not user.is_staff:
                    user.is_staff = True
                    user.save(update_fields=["is_staff"])
                user.groups.add(group)
                self.stdout.write(f"{user.email} is now in {GROUP_NAME}.")
        verb = "Created" if created else "Updated"
        done = f'{verb} the "{GROUP_NAME}" group with {len(permissions)} permissions.'
        self.stdout.write(self.style.SUCCESS(done))
