"""python manage.py purge_carts [--days 30]: delete guest carts nobody has touched for a while.

Customers' carts are never deleted. Run it daily from cron in production.
https://docs.djangoproject.com/en/5.2/howto/custom-management-commands/
"""

from django.core.management.base import BaseCommand, CommandError

from cart.services import purge_stale_guest_carts


class Command(BaseCommand):
    help = "Delete guest carts that have not changed for --days days (default 30; 0 deletes all)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, **options):
        days = options["days"]
        if days < 0:
            raise CommandError("--days can't be negative.")
        deleted = purge_stale_guest_carts(days=days)
        carts = f"{deleted} guest cart{'s' if deleted != 1 else ''}"
        if days:
            message = f"Deleted {carts} unchanged for {days} day{'s' if days != 1 else ''} or more."
        else:
            message = f"Deleted {carts}."
        self.stdout.write(self.style.SUCCESS(message))
