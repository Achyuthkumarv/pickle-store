"""manage.py send_whatsapp_updates: send WhatsApp updates still waiting (after a temporary
problem such as a network error or Meta's rate limit). Run it every few minutes from cron."""

from django.core.management.base import BaseCommand

from notifications.services import send_due


class Command(BaseCommand):
    help = "Send WhatsApp order updates that are waiting to be (re)tried."

    def handle(self, *args, **options):
        tried = send_due()
        self.stdout.write(f"Tried {tried} waiting WhatsApp update{'s' if tried != 1 else ''}.")
