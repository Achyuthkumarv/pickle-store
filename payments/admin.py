"""Webhook deliveries in the admin, read-only: they are a record of what Razorpay sent.

https://docs.djangoproject.com/en/5.2/ref/contrib/admin/ (has_*_permission, readonly_fields)
"""

import json

from django.contrib import admin
from django.utils.html import format_html

from .models import WebhookEvent


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    list_display = ("short_event_id", "event_type", "processed", "received_at")
    list_display_links = ("short_event_id",)
    list_filter = ("event_type", "processed")
    search_fields = ("event_id", "event_type")
    date_hierarchy = "received_at"
    fields = ("event_id", "event_type", "processed", "error", "received_at", "pretty_payload")
    readonly_fields = fields

    @admin.display(description="event id", ordering="event_id")
    def short_event_id(self, obj):
        """The first 20 characters (a body hash fallback is 64); the view page shows it all."""
        event_id = obj.event_id
        return event_id if len(event_id) <= 21 else f"{event_id[:20]}…"

    @admin.display(description="payload")
    def pretty_payload(self, obj):
        text = json.dumps(obj.payload, indent=2, sort_keys=True, ensure_ascii=False)
        return format_html(
            '<pre style="margin:0;white-space:pre-wrap;overflow-wrap:anywhere;">{}</pre>', text
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
