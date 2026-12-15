"""Coloured labels for an order's status and payment in the admin (order list, order page,
dashboard). Every label is words first, the colour only helps scanning; static/css/admin.css
defines the tones for the light and dark admin themes. format_html escapes the label:
https://docs.djangoproject.com/en/5.2/ref/utils/#django.utils.html.format_html
"""

from django.utils.html import format_html

from catalog.templatetags.money import rupee

from .models import OrderStatus, PaymentMethod, PaymentStatus

STATUS_TONES = {
    OrderStatus.PENDING_PAYMENT: "wait",
    OrderStatus.CONFIRMED: "new",
    OrderStatus.PROCESSING: "busy",
    OrderStatus.SHIPPED: "shipped",
    OrderStatus.DELIVERED: "done",
    OrderStatus.CANCELLED: "off",
}


def badge(label, tone):
    return format_html('<span class="store-badge store-badge--{}">{}</span>', tone, label)


def status_badge(order):
    return badge(order.get_status_display(), STATUS_TONES.get(order.status, "off"))


def payment_label(order):
    """(label, tone) for the order's payment, e.g. ("COD: to collect", "new")."""
    method, status = order.payment_method, order.payment_status
    cancelled = order.status == OrderStatus.CANCELLED
    if status == PaymentStatus.REFUNDED:
        return "Refunded", "off"
    if method == PaymentMethod.NONE:
        return "Nothing to pay", "off"
    if status == PaymentStatus.COD_COLLECTED:
        # Cash taken for an order that was cancelled afterwards has to go back to the customer.
        return "COD: collected", "alert" if cancelled else "done"
    if status == PaymentStatus.PAID:
        if cancelled:
            return "Paid, not refunded", "alert"
        if order.refunded_amount > 0:
            return f"Paid, {rupee(order.refunded_amount)} refunded", "done"
        return "Paid online", "done"
    if cancelled:
        return "Not paid", "off"
    if method == PaymentMethod.COD:
        return "COD: to collect", "new"
    if order.is_payment_held:
        return "Confirming payment", "wait"
    if status == PaymentStatus.FAILED:
        return "Payment failed", "alert"
    return "Not paid yet", "wait"


def payment_badge(order):
    return badge(*payment_label(order))


def attention_flag(order):
    """A red "⚠" for orders flagged needs_attention (with words for screen readers), else ""."""
    if not order.needs_attention:
        return ""
    return format_html(
        '<span class="store-flag" title="{}">⚠<span class="visually-hidden"> {}</span></span>',
        "Needs attention: read the note on the order page",
        "needs attention",
    )
