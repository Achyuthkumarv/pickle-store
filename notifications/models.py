"""WhatsApp order updates sent to customers, and the replies customers send back.

WhatsAppMessage is an outbox: the row is written in the same transaction as the order change
that calls for it (so nothing is lost if sending fails) and sent after the commit;
manage.py send_whatsapp_updates retries the ones that hit a temporary problem. Its status follows
Meta's delivery reports (the webhook): sent, delivered, read, or failed with Meta's error.
https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/status
"""

from django.db import models
from django.db.models import Q


class WhatsAppMessage(models.Model):
    class Kind(models.TextChoices):
        CONFIRMED = "confirmed", "Order confirmed"
        SHIPPED = "shipped", "Order shipped"
        CANCELLED = "cancelled", "Order cancelled"
        REFUNDED = "refunded", "Refund"

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting to send"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        READ = "read", "Read"
        FAILED = "failed", "Failed"

    order = models.ForeignKey(
        "orders.Order", on_delete=models.CASCADE, related_name="whatsapp_messages"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    # One message per order and key: "confirmed", "shipped", "cancelled", "refunded:<refund id>".
    key = models.CharField(max_length=80)
    to = models.CharField("sent to", max_length=20, help_text="Country code and number, no +.")
    template = models.CharField(max_length=100)
    language = models.CharField(max_length=10)
    parameters = models.JSONField(default=dict)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    wamid = models.CharField("WhatsApp message id", max_length=200, blank=True)
    error_code = models.IntegerField(null=True, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    status_changed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = "WhatsApp update"
        constraints = [
            models.UniqueConstraint(fields=["order", "key"], name="whatsapp_once_per_order_key"),
            models.UniqueConstraint(
                fields=["wamid"], condition=~Q(wamid=""), name="whatsapp_unique_wamid"
            ),
        ]
        indexes = [models.Index(fields=["status", "last_attempt_at"])]

    def __str__(self):
        return f"{self.get_kind_display()} for {self.order} ({self.get_status_display()})"


class WhatsAppReply(models.Model):
    """A message a customer sent to the store's WhatsApp Business number (usually a reply to an
    order update). Emailed to the store and listed in the admin, since the Cloud API number has
    no phone app to read it in."""

    wamid = models.CharField("WhatsApp message id", max_length=200, unique=True)
    from_number = models.CharField("from", max_length=20)
    name = models.CharField("WhatsApp name", max_length=200, blank=True)
    message_type = models.CharField(max_length=30)
    text = models.TextField(blank=True)
    order = models.ForeignKey(
        "orders.Order",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="whatsapp_replies",
        help_text="The customer's latest order with this mobile number, if any.",
    )
    sent_at = models.DateTimeField()
    is_read = models.BooleanField("read", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-sent_at", "-pk"]
        verbose_name = "WhatsApp message from a customer"
        verbose_name_plural = "WhatsApp messages from customers"

    def __str__(self):
        return f"{self.name or self.from_number}: {self.text[:40] or self.message_type}"
