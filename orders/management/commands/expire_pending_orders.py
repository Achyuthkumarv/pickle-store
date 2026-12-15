"""Cancel online orders that were never paid: `python manage.py expire_pending_orders --hours 48`.

Meant to run daily (cron, Phase 9) so the admin's "waiting for payment" list stays short. Each
order is checked again under its row lock (orders.services.expire_unpaid_order), so one paid a
moment ago is left alone; a payment that arrives after the cancellation is still recorded by
mark_paid() and the order flagged for a refund. An order with a Razorpay order is first checked
with Razorpay (payments.services.reconcile_order): one paid without the checkout or the webhook
getting through is marked paid instead, and one Razorpay can't be asked about is left for the
next run (never cancelled blind).
https://docs.djangoproject.com/en/5.2/howto/custom-management-commands/
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalog.templatetags.money import rupee
from orders.models import Order
from orders.services import UNPAID_ONLINE, expire_unpaid_order
from payments.services import PaymentGatewayError, reconcile_order


class Command(BaseCommand):
    help = "Cancel online orders still waiting for payment after --hours hours (default 48)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours",
            type=int,
            default=48,
            help="Cancel orders placed more than this many hours ago (default 48).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only list the orders that would be cancelled.",
        )

    def handle(self, *args, **options):
        hours, dry_run = options["hours"], options["dry_run"]
        if hours < 1:
            raise CommandError("--hours must be 1 or more.")
        cutoff = timezone.now() - timedelta(hours=hours)
        stale = Order.objects.filter(created_at__lt=cutoff, **UNPAID_ONLINE).order_by("pk")
        done = 0
        for order in stale:
            placed = timezone.localtime(order.created_at).strftime("%d %b %Y %H:%M")
            line = f"{order.number} (placed {placed}, {rupee(order.total)})"
            if dry_run:
                self.stdout.write(f"Would cancel {line}")
                done += 1
                continue
            try:
                if reconcile_order(order):
                    self.stdout.write(f"Paid at Razorpay, marked paid instead: {line}")
                    continue
            except PaymentGatewayError as error:
                self.stdout.write(f"Skipped {line}: couldn't check it with Razorpay ({error})")
                continue
            if expire_unpaid_order(order):
                self.stdout.write(f"Cancelled {line}")
                done += 1
        verb = "would be cancelled" if dry_run else "cancelled"
        self.stdout.write(
            self.style.SUCCESS(f"{done} unpaid order{'s' if done != 1 else ''} {verb}.")
        )
