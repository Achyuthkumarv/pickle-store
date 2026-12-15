from django.core.mail.backends.base import BaseEmailBackend


class FailingBackend(BaseEmailBackend):
    """Simulates an SMTP outage."""

    def send_messages(self, email_messages):
        raise ConnectionRefusedError("SMTP server unavailable")
