"""Razorpay webhook deliveries, one row per event (PLAN.md data model: payments.WebhookEvent).

Razorpay delivers each event at least once, retries for 24 hours until it gets a 2xx and may
deliver events out of order, so the X-Razorpay-Event-Id header is stored as a unique key and an
event is only processed once: https://razorpay.com/docs/webhooks/best-practices/
The payload is the event as Razorpay sent it (after its signature was checked on the raw body).
"""

from django.db import models


class WebhookEvent(models.Model):
    event_id = models.CharField(max_length=64, unique=True)
    event_type = models.CharField(max_length=64)
    payload = models.JSONField()
    processed = models.BooleanField(default=False)
    error = models.TextField(blank=True, help_text="Why processing failed (Razorpay retries).")
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = "webhook event"

    def __str__(self):
        return f"{self.event_type} ({self.event_id})"
