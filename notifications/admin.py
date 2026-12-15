"""WhatsApp in the admin: every update sent (with Meta's delivery status and any error), and the
messages customers sent back. Both are records, so nothing here can be edited by hand.
https://docs.djangoproject.com/en/5.2/ref/contrib/admin/
"""

from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html

from core.templatetags.phone import format_phone

from . import services
from .models import WhatsAppMessage, WhatsAppReply


def _when(value):
    if value is None:
        return "—"
    return date_format(timezone.localtime(value), "j M Y, H:i")


def _order_link(order):
    if order is None:
        return "—"
    url = reverse("admin:orders_order_change", args=[order.pk])
    return format_html('<a href="{}">{}</a>', url, order.number)


class WhatsAppMessageInline(admin.TabularInline):
    """The order page's WhatsApp log (added to OrderAdmin.inlines)."""

    model = WhatsAppMessage
    extra = 0
    can_delete = False
    fields = ("update", "status_text", "sent_to", "when", "problem")
    readonly_fields = fields
    verbose_name = "WhatsApp update"
    verbose_name_plural = "WhatsApp updates"

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="update")
    def update(self, message):
        return message.get_kind_display()

    @admin.display(description="status")
    def status_text(self, message):
        return message.get_status_display()

    @admin.display(description="to")
    def sent_to(self, message):
        return format_phone(message.to)

    @admin.display(description="when")
    def when(self, message):
        return _when(message.status_changed_at or message.created_at)

    @admin.display(description="problem")
    def problem(self, message):
        return message.error or "—"


@admin.register(WhatsAppMessage)
class WhatsAppMessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "order_number", "kind", "status", "sent_to", "problem")
    list_filter = ("status", "kind")
    search_fields = ("order__number", "to", "wamid")
    search_help_text = "Order number, mobile number or WhatsApp message id."
    list_select_related = ("order",)
    date_hierarchy = "created_at"
    fields = (
        "order_number",
        "kind",
        "status",
        "sent_to",
        "template",
        "language",
        "parameters",
        "wamid",
        "attempts",
        "error_code",
        "error",
        "created_at",
        "sent_at",
        "status_changed_at",
    )
    readonly_fields = fields
    actions = ["send_again"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Nothing on the page is editable; the list's action still needs "change" (obj=None).
        return obj is None and super().has_change_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="order", ordering="order__number")
    def order_number(self, message):
        return _order_link(message.order)

    @admin.display(description="to", ordering="to")
    def sent_to(self, message):
        return format_phone(message.to)

    @admin.display(description="problem")
    def problem(self, message):
        return message.error or "—"

    @admin.action(
        description="Try sending the selected failed updates again", permissions=["change"]
    )
    def send_again(self, request, queryset):
        failed = list(queryset.filter(status=WhatsAppMessage.Status.FAILED))
        sent = sum(
            1
            for message in failed
            if (result := services.retry_failed(message)) is not None
            and result.status == WhatsAppMessage.Status.SENT
        )
        skipped = queryset.count() - len(failed)
        self.message_user(request, f"{sent} of {len(failed)} failed update(s) sent this time.")
        if skipped:
            self.message_user(
                request,
                f"{skipped} update(s) hadn't failed, so they were left alone.",
                messages.INFO,
            )


@admin.register(WhatsAppReply)
class WhatsAppReplyAdmin(admin.ModelAdmin):
    """Messages customers sent to the WhatsApp Business number. Opening one marks it read. They
    are also emailed to the store's support address when they arrive."""

    list_display = ("sent_at", "sender", "text_start", "order_number", "is_read")
    list_filter = ("is_read",)
    search_fields = ("name", "from_number", "text", "order__number")
    list_select_related = ("order",)
    date_hierarchy = "sent_at"
    fields = ("sender", "text", "message_type", "order_number", "sent_at", "is_read", "reply")
    readonly_fields = fields
    actions = ["mark_read", "mark_unread"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if request.method == "GET" and super().has_change_permission(request):
            try:
                WhatsAppReply.objects.filter(pk=unquote(object_id), is_read=False).update(
                    is_read=True
                )
            except ValueError:
                pass  # not an id: Django's view reports it
        return super().change_view(request, object_id, form_url, extra_context)

    @admin.display(description="from", ordering="name")
    def sender(self, reply):
        number = format_phone(reply.from_number)
        return f"{reply.name} ({number})" if reply.name else number

    @admin.display(description="message")
    def text_start(self, reply):
        text = reply.text or f"[{reply.message_type}]"
        return text if len(text) <= 80 else f"{text[:77]}…"

    @admin.display(description="order", ordering="order__number")
    def order_number(self, reply):
        return _order_link(reply.order)

    @admin.display(description="reply")
    def reply(self, reply):
        return format_html(
            '<a href="https://wa.me/{}" target="_blank" rel="noopener">Reply from WhatsApp on '
            "your phone</a> (opens a chat with the customer from your own WhatsApp number)",
            reply.from_number,
        )

    @admin.action(description="Mark selected messages as read", permissions=["change"])
    def mark_read(self, request, queryset):
        updated = queryset.update(is_read=True)
        self.message_user(request, f"{updated} message(s) marked as read.")

    @admin.action(description="Mark selected messages as unread", permissions=["change"])
    def mark_unread(self, request, queryset):
        updated = queryset.update(is_read=False)
        self.message_user(request, f"{updated} message(s) marked as unread.")
