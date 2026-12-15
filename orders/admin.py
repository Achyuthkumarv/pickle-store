"""Orders in the admin: the owner's work list and the order page with its next-step buttons.

The status only changes through orders.services, called from orders/workflow.py by the buttons on
the order page (POST views added with get_urls) and the bulk actions on the list. Money, payment
details and the status are read-only in the form. Orders can't be added (they come from checkout)
or deleted (they are cancelled instead). Refunds need the "orders.refund_order" permission on top
of "change" (Order.Meta.permissions; superusers have it).
Options, get_urls, change_view: https://docs.djangoproject.com/en/5.2/ref/contrib/admin/
Actions, their permissions and confirmation pages: https://docs.djangoproject.com/en/5.2/ref/contrib/admin/actions/
"""

import csv
import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote

from django import forms
from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.contrib.admin.utils import unquote
from django.contrib.admin.widgets import AdminTextInputWidget
from django.contrib.auth import get_permission_codename
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html, format_html_join

from catalog.templatetags.money import rupee
from core.admin_forms import CheckedSeenValuesMixin
from core.templatetags.phone import format_phone
from notifications.admin import WhatsAppMessageInline
from payments.services import PaymentError, refund_order

from . import services, workflow
from .badges import attention_flag, payment_badge, status_badge
from .emails import send_order_confirmation
from .forms import LowercaseEmailField, MobileNumberField, PincodeField, TextField, clean_text
from .models import Order, OrderItem, OrderStatus, OrderStatusLog, PaymentMethod, PaymentStatus
from .services import InvalidTransition

# A search that is only digits and phone punctuation also looks in the mobile numbers, whatever
# way the number was typed: "+91 98765 43210", "098765-43210", "98765".
PHONE_SEARCH = re.compile(r"[0-9+()\s.-]+")
# Characters that make a spreadsheet treat a cell as a formula (OWASP "CSV injection").
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# Skipped orders listed one per line in a bulk action's message; the rest are counted.
SKIPPED_SHOWN = 10


def phone_digits(term):
    """The 10-digit (or partial, at least 5 digits) mobile number in a search, or ""."""
    term = term.strip()
    if not term or not PHONE_SEARCH.fullmatch(term):
        return ""
    digits = re.sub(r"[^0-9]", "", term)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) >= 5 else ""


def local_time(value, short=False):
    """ "25 Sep 2026, 14:05" in the store's time zone (Asia/Kolkata), or "—". short: without the
    year when it is this year ("25 Sep, 14:05")."""
    if value is None:
        return "—"
    value = timezone.localtime(value)
    if short and value.year == timezone.localdate().year:
        return date_format(value, "j M, H:i")
    return date_format(value, "j M Y, H:i")


def customer_contact_links(order, store_name):
    """tel: and WhatsApp links for the customer's mobile number ({} when it isn't a mobile)."""
    digits = re.sub(r"[^0-9]", "", format_phone(order.phone))
    if len(digits) != 12:  # format_phone gives "+91 98765 43210" for any Indian mobile
        return {}
    text = f"Hi {order.first_name}, this is {store_name} about your order {order.number}."
    return {
        "tel": f"tel:+{digits}",
        "whatsapp": f"https://wa.me/{digits}?text={quote(text, safe='')}",
    }


# ---------- The change form ----------


class SuggestionsInput(AdminTextInputWidget):
    """A text box offering suggestions while typing (an HTML <datalist>); any text is allowed.
    https://html.spec.whatwg.org/multipage/form-elements.html#the-datalist-element"""

    def __init__(self, suggestions, attrs=None):
        super().__init__(attrs)
        self.suggestions = tuple(suggestions)

    def render(self, name, value, attrs=None, renderer=None):
        attrs = dict(attrs or {})
        list_id = f"{attrs.get('id') or f'id_{name}'}_suggestions"
        attrs["list"] = list_id
        box = super().render(name, value, attrs, renderer)
        options = format_html_join("", '<option value="{}">', ((s,) for s in self.suggestions))
        return format_html('{}<datalist id="{}">{}</datalist>', box, list_id, options)


class NoteTextField(TextField):
    """Several lines of text without control characters (checkout's cleaning, lines kept)."""

    def __init__(self, **kwargs):
        super().__init__(multiline=True, **kwargs)


# The order fields staff can edit on the order page. Each carries the value it had when the page
# was drawn (core.admin_forms), so saving never writes back a field nobody touched, and a field
# changed here that someone else changed meanwhile comes back for review instead of being
# overwritten. The staff notes and the "needs attention" flag aren't form fields at all: notes
# are only ever added (services.add_note) and the flag has its own buttons, because payments,
# refunds and webhooks write both while the page may be open.
EDITABLE_FIELDS = (
    "full_name",
    "phone",
    "email",
    "line1",
    "line2",
    "city",
    "state",
    "pincode",
    "customer_note",
    "tracking_courier",
    "tracking_number",
)


class OrderAdminForm(CheckedSeenValuesMixin, forms.ModelForm):
    """The order page's form. Contact details are checked the way checkout checks them (a
    10-digit Indian mobile, a 6-digit PIN code, no control characters), so courier labels, the
    track-order page and the spreadsheet export get clean values."""

    seen_fields = EDITABLE_FIELDS

    new_note = NoteTextField(
        label="Add a note",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "cols": 60}),
        help_text=(
            "Only staff see notes. Yours is added at the end with the date and your email; "
            "earlier lines can't be changed."
        ),
    )

    class Meta:
        model = Order
        fields = EDITABLE_FIELDS
        field_classes = {
            "full_name": TextField,
            "phone": MobileNumberField,
            "email": LowercaseEmailField,
            "line1": TextField,
            "line2": TextField,
            "city": TextField,
            "pincode": PincodeField,
            "customer_note": NoteTextField,
            "tracking_courier": TextField,
            "tracking_number": TextField,
        }
        widgets = {
            "tracking_courier": SuggestionsInput(workflow.COURIERS),
            "customer_note": forms.Textarea(attrs={"rows": 3, "cols": 60}),
        }
        help_texts = {
            "phone": "10-digit mobile number; +91 and spaces are fine, they are removed.",
            "tracking_courier": "The courier company, e.g. DTDC or India Post.",
            "tracking_number": (
                "The consignment (AWB) number from the courier receipt. The customer is emailed "
                "the courier and this number when you mark the order shipped."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        phone = self.fields.get("phone")
        if phone is not None:
            # Room for "+91 98765 43210"; the stored value is still the 10 digits.
            phone.widget.attrs.update({"maxlength": "20", "inputmode": "tel"})
        pincode = self.fields.get("pincode")
        if pincode is not None:
            pincode.widget.attrs.update({"inputmode": "numeric"})

    def clean_new_note(self):
        return clean_text(self.cleaned_data.get("new_note") or "", multiline=True)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    fields = ("product_name", "size_label", "quantity", "price", "total")
    readonly_fields = fields
    verbose_name = "item"
    verbose_name_plural = "items in this order"

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="price")
    def price(self, item):
        return rupee(item.unit_price)

    @admin.display(description="line total")
    def total(self, item):
        return rupee(item.line_total)


class OrderStatusLogInline(admin.TabularInline):
    model = OrderStatusLog
    extra = 0
    can_delete = False
    fields = ("when", "from_status", "to_status", "changed_by", "note")
    readonly_fields = fields
    verbose_name_plural = "history"

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("changed_by")

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="when")
    def when(self, log):
        return local_time(log.created_at)


# ---------- The order list ----------


class OrderQueueFilter(admin.SimpleListFilter):
    """Work lists the dashboard links to (orders/workflow.py defines them):
    https://docs.djangoproject.com/en/5.2/ref/contrib/admin/filters/#using-a-simplelistfilter"""

    title = "to-do list"
    parameter_name = "todo"
    QUEUES = {
        "fulfil": ("To pack and ship (confirmed or processing)", workflow.to_fulfil),
        "unpaid": ("Unpaid for over an hour", workflow.unpaid_overdue),
        "cash": ("Cash on Delivery: cash to collect", workflow.cash_to_collect),
    }

    def lookups(self, request, model_admin):
        return [(key, label) for key, (label, _) in self.QUEUES.items()]

    def queryset(self, request, queryset):
        if self.value() in self.QUEUES:
            return queryset.filter(self.QUEUES[self.value()][1]())
        return queryset


class PlacedDateFilter(admin.DateFieldListFilter):
    """Django's date filter on created_at ("Today", "Past 7 days", ...), titled "By date placed"."""

    def __init__(self, field, request, params, model, model_admin, field_path):
        super().__init__(field, request, params, model, model_admin, field_path)
        self.title = "date placed"


@dataclass(frozen=True)
class Step:
    """A next-step button on the order page."""

    key: str
    label: str
    url: str
    tone: str = "secondary"  # primary, secondary or danger
    kind: str = "post"  # post: one click (a POST form); link: opens a page (cancel, refund)
    confirm: str = ""  # asked before a one-click step (static/js/admin.js)
    blocked: str = ""  # why the button is disabled
    hint: str = ""  # a line under the button


class RefundForm(forms.Form):
    amount = forms.DecimalField()  # replaced in __init__ with the order's limits
    reason = forms.CharField(
        max_length=200,
        help_text="Saved on the order, e.g. “Jar arrived broken” or “Customer cancelled”.",
    )
    refunded_before = forms.DecimalField(max_digits=10, decimal_places=2, widget=forms.HiddenInput)

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        balance = order.refundable_amount
        # Razorpay refunds at least ₹1; refund_blocker() keeps orders with less left off this page.
        smallest = workflow.SMALLEST_REFUND
        self.fields["amount"] = forms.DecimalField(
            label="Amount to refund (₹)",
            max_digits=10,
            decimal_places=2,
            min_value=smallest,
            max_value=balance,
            initial=balance,
            help_text=f"Anything from {rupee(smallest)} up to {rupee(balance)}.",
            error_messages={
                "max_value": f"You can refund at most {rupee(balance)} on this order.",
                "min_value": f"The smallest refund is {rupee(smallest)}.",
            },
            widget=forms.NumberInput(attrs={"inputmode": "decimal"}),
        )
        self.order_fields(["amount", "reason", "refunded_before"])


class CancelForm(forms.Form):
    reason = forms.CharField(
        max_length=200,
        required=False,
        label="Reason (optional)",
        help_text="Saved in the order's history, e.g. “Customer asked to cancel on the phone”.",
    )


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    form = OrderAdminForm
    # Most useful first, so a phone (or a laptop with both sidebars open) shows the order, where it
    # is and what it is worth without scrolling sideways. A ⚠ after the number marks orders that
    # need attention (the "needs attention" filter lists them).
    list_display = (
        "order_number",
        "status_badge",
        "payment_badge",
        "amount",
        "full_name",
        "mobile",
        "placed",
    )
    # The payment badge names the method ("COD: to collect", "Paid online"); the method itself is
    # a filter, not a column, so the list fits a laptop with both sidebars open.
    list_filter = (
        OrderQueueFilter,
        "status",
        "payment_status",
        "payment_method",
        "needs_attention",
        ("created_at", PlacedDateFilter),
    )
    search_fields = (
        "number",
        "full_name",
        "phone",
        "email",
        "razorpay_payment_id",
        "razorpay_order_id",
    )
    search_help_text = (
        "Order number, customer name, mobile number (any format), email or Razorpay payment id."
    )
    date_hierarchy = "created_at"
    list_per_page = 50
    ordering = ("-created_at",)
    # Every column comes from the order row itself, so the list needs no select_related()
    # (orders/tests/test_admin.py checks the number of queries does not grow with the orders).
    inlines = [OrderItemInline, OrderStatusLogInline, WhatsAppMessageInline]
    readonly_fields = (
        "current_status",
        "account",
        "amounts",
        "payment_method",
        "payment_state",
        "paid_at",
        "razorpay_order_id",
        "razorpay_payment_id",
        "razorpay_refund_id",
        "refunded",
        "shipped_at",
        "delivered_at",
        "stock_taken",
        "attention",
        "notes",
        "whatsapp",
    )
    # The items table is shown after "Delivery address"
    # (templates/admin/orders/order/change_form.html).
    fieldsets = (
        ("Customer", {"fields": ("full_name", "phone", "email", "account", "whatsapp")}),
        (
            "Delivery address",
            {"fields": ("line1", "line2", "city", "state", "pincode", "customer_note")},
        ),
        (
            "Fulfilment",
            {
                "fields": (
                    "current_status",
                    "tracking_courier",
                    "tracking_number",
                    "shipped_at",
                    "delivered_at",
                    "stock_taken",
                )
            },
        ),
        ("Staff notes", {"fields": ("attention", "notes", "new_note")}),
        ("Amounts", {"fields": ("amounts",)}),
        (
            "Payment",
            {
                "fields": (
                    "payment_method",
                    "payment_state",
                    "paid_at",
                    "razorpay_order_id",
                    "razorpay_payment_id",
                    "razorpay_refund_id",
                    "refunded",
                )
            },
        ),
    )
    actions = [
        "mark_processing",
        "mark_shipped",
        "mark_delivered",
        "mark_cod_collected",
        "cancel_orders",
        "refund_full",
        "export_csv",
        "resend_confirmation_email",
    ]

    # ----- Permissions -----

    def has_add_permission(self, request):
        return False  # orders come from checkout

    def has_delete_permission(self, request, obj=None):
        return False  # orders are cancelled, never deleted

    def has_refund_permission(self, request):
        """The custom "orders.refund_order" permission (checked by the refund page and action):
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/actions/#setting-permissions-for-actions"""
        codename = get_permission_codename("refund", self.opts)
        return request.user.has_perm(f"{self.opts.app_label}.{codename}")

    # ----- The list -----

    @admin.display(description="status", ordering="status")
    def status_badge(self, order):
        return status_badge(order)

    @admin.display(description="payment", ordering="payment_status")
    def payment_badge(self, order):
        return payment_badge(order)

    @admin.display(description="order", ordering="number")
    def order_number(self, order):
        flag = attention_flag(order)
        return format_html("{} {}", order.number, flag) if flag else order.number

    @admin.display(description="total", ordering="total")
    def amount(self, order):
        return rupee(order.total)

    @admin.display(description="mobile number", ordering="phone")
    def mobile(self, order):
        number = format_phone(order.phone)
        tel = customer_contact_links(order, "").get("tel")
        return format_html('<a href="{}">{}</a>', tel, number) if tel else number

    @admin.display(description="placed", ordering="created_at")
    def placed(self, order):
        return local_time(order.created_at, short=True)

    def get_search_results(self, request, queryset, search_term):
        """The usual search, plus mobile numbers typed with +91, spaces or dashes (the pattern in
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.get_search_results).
        The incoming queryset already has the list filters applied, so they still count."""
        found, may_have_duplicates = super().get_search_results(request, queryset, search_term)
        digits = phone_digits(search_term)
        if digits:
            found |= queryset.filter(phone__contains=digits)
        return found, may_have_duplicates

    # ----- The form -----

    @admin.display(description="status")
    def current_status(self, order):
        return status_badge(order)

    @admin.display(description="payment")
    def payment_state(self, order):
        return payment_badge(order)

    @admin.display(description="customer account")
    def account(self, order):
        # Plain text: the "Customer account" link is in the panel above, for staff allowed to
        # open customer accounts (OrderAdmin.order_panel).
        if order.user_id is None:
            return "Guest checkout (no account)"
        return f"Registered customer ({order.user})"

    @admin.display(description="WhatsApp updates")
    def whatsapp(self, order):
        if not order.whatsapp_updates:
            return "No (email only)"
        return f"Yes, asked for at checkout on {local_time(order.whatsapp_opted_in_at)}"

    @admin.display(description="needs attention")
    def attention(self, order):
        if order.needs_attention:
            return "Yes: see the warning at the top of the page."
        return "No"

    @admin.display(description="notes so far")
    def notes(self, order):
        """The ledger: dated lines from payments, refunds, webhooks and staff (read-only)."""
        if not order.admin_note.strip():
            return "No notes yet."
        return format_html('<pre class="store-notes">{}</pre>', order.admin_note)

    @admin.display(description="amounts")
    def amounts(self, order):
        rows = [("Items", rupee(order.subtotal))]
        if order.discount_amount:
            coupon = f" ({order.coupon_code})" if order.coupon_code else ""
            rows.append((f"Discount{coupon}", f"−{rupee(order.discount_amount)}"))
        rows.append(("Delivery", rupee(order.shipping_charge) if order.shipping_charge else "Free"))
        if order.cod_charge:
            rows.append(("COD charge", rupee(order.cod_charge)))
        rows.append(("Total", rupee(order.total)))
        if order.refunded_amount:
            rows.append(("Refunded", f"−{rupee(order.refunded_amount)}"))
        body = format_html_join("", "<tr><th scope='row'>{}</th><td>{}</td></tr>", rows)
        return format_html('<table class="store-amounts">{}</table>', body)

    @admin.display(description="refunded so far")
    def refunded(self, order):
        return rupee(order.refunded_amount) if order.refunded_amount else "Nothing"

    @admin.display(description="jars taken from stock", boolean=True)
    def stock_taken(self, order):
        return order.stock_deducted

    def save_model(self, request, obj, form, change):
        """Save only the fields the person changed on the page (OrderAdminForm, core.admin_forms),
        then add their note to the ledger (services.add_note locks the row and appends, so lines
        a payment or webhook wrote meanwhile stay).

        A payment webhook may update the same order while the form is open; writing every column
        back would undo it (status, payment status, stock flags, the ledger, the flag).
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.save_model
        https://docs.djangoproject.com/en/5.2/ref/models/instances/#specifying-which-fields-to-save
        """
        if not change:
            super().save_model(request, obj, form, change)
            return
        fields = form.changed_model_fields()
        if fields:
            obj.save(update_fields=fields)
        note = form.cleaned_data.get("new_note")
        if note:
            services.add_note(obj, note, by=request.user)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """The order page, with the next-step panel above the form (the documented way to add
        context: https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#other-methods)."""
        try:
            order = self.get_queryset(request).get(pk=unquote(object_id))
        except (Order.DoesNotExist, ValidationError, ValueError):
            order = None  # Django's own view reports the missing order
        if order is not None:
            extra_context = {
                **(extra_context or {}),
                "order_panel": self.order_panel(request, order),
            }
        return super().change_view(request, object_id, form_url, extra_context)

    def order_panel(self, request, order):
        store_name = request.site_config.store_name
        links = []
        if order.has_invoice:
            links.append(("View invoice", order.get_invoice_url(), True))
        links.append(("View as customer", order.get_absolute_url(), True))
        contact = customer_contact_links(order, store_name)
        if contact:
            links.append((f"Call {format_phone(order.phone)}", contact["tel"], False))
            links.append(("WhatsApp", contact["whatsapp"], True))
        links.append(
            ("Email", f"mailto:{order.email}?subject={quote(f'Your order {order.number}')}", False)
        )
        if order.user_id is not None and request.user.has_perm("accounts.view_user"):
            links.append(
                (
                    "Customer account",
                    reverse("admin:accounts_user_change", args=[order.user_id]),
                    False,
                )
            )
        can_change = self.has_change_permission(request, order)
        return {
            "status_badge": status_badge(order),
            "payment_badge": payment_badge(order),
            "placed": local_time(order.created_at),
            "can_change": can_change,
            "resolve_url": reverse("admin:orders_order_step", args=[order.pk, "resolve"]),
            "flag_url": reverse("admin:orders_order_step", args=[order.pk, "flag"]),
            "steps": self.order_steps(request, order),
            "links": [
                {"label": label, "url": url, "new_tab": new_tab} for label, url, new_tab in links
            ],
        }

    def order_steps(self, request, order):
        """The buttons for what can happen next, most likely first (none without "change")."""
        if not self.has_change_permission(request, order):
            return []

        def step_url(key):
            return reverse("admin:orders_order_step", args=[order.pk, key])

        status, steps = order.status, []
        online = order.payment_method == PaymentMethod.RAZORPAY
        if status == OrderStatus.PENDING_PAYMENT and online:
            steps.append(
                Step(
                    "check-payment",
                    "Check payment with Razorpay",
                    step_url("check-payment"),
                    tone="primary" if order.is_payment_held else "secondary",
                    hint="Asks Razorpay whether the customer has paid; a paid order is confirmed.",
                )
            )
        if status == OrderStatus.CONFIRMED:
            steps.append(
                Step(
                    "process",
                    "Start processing",
                    step_url("process"),
                    tone="primary",
                    hint="You are packing it. The customer sees “Processing”.",
                )
            )
        if status in workflow.NOT_SENT:
            missing = workflow.missing_shipping_details(order)
            steps.append(
                Step(
                    "ship",
                    "Mark as shipped",
                    step_url("ship"),
                    tone="primary" if status == OrderStatus.PROCESSING else "secondary",
                    confirm=(
                        f"Mark {order.number} as shipped? {order.full_name} will be emailed the "
                        f"courier and tracking number ({order.tracking_number})."
                    ),
                    blocked=(
                        f"First type {missing} under Fulfilment below and press “Save shipping "
                        "details”."
                        if missing
                        else ""
                    ),
                    hint="Emails the customer the courier and tracking number.",
                )
            )
        if status == OrderStatus.SHIPPED:
            steps.append(
                Step(
                    "deliver",
                    "Mark delivered",
                    step_url("deliver"),
                    tone="primary",
                    confirm=f"Mark {order.number} as delivered?",
                    hint="When the courier shows it delivered.",
                )
            )
        if order.payment_status == PaymentStatus.COD_PENDING and status != OrderStatus.CANCELLED:
            steps.append(
                Step(
                    "collect-cash",
                    "Cash collected",
                    step_url("collect-cash"),
                    tone="primary" if status == OrderStatus.DELIVERED else "secondary",
                    confirm=f"Record {rupee(order.total)} cash as collected for {order.number}?",
                    hint=f"When you have the {rupee(order.total)} cash for this order.",
                )
            )
        if workflow.cancel_plan(order).allowed:
            steps.append(
                Step(
                    "cancel",
                    "Cancel order…",
                    reverse("admin:orders_order_cancel", args=[order.pk]),
                    tone="danger",
                    kind="link",
                    hint="Asks you to confirm first.",
                )
            )
        if self.has_refund_permission(request) and not workflow.refund_blocker(order):
            steps.append(
                Step(
                    "refund",
                    "Refund…",
                    reverse("admin:orders_order_refund", args=[order.pk]),
                    tone="danger",
                    kind="link",
                    hint=f"Up to {rupee(order.refundable_amount)} back to the customer.",
                )
            )
        return steps

    # ----- Views for the order page's buttons -----

    def get_urls(self):
        """The order page's buttons, before the admin's own patterns (which match nearly
        anything), each wrapped in admin_view (staff only, never cached, CSRF-protected):
        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.get_urls"""
        view = self.admin_site.admin_view
        return [
            path(
                "<int:object_id>/step/<slug:step>/", view(self.step_view), name="orders_order_step"
            ),
            path("<int:object_id>/cancel/", view(self.cancel_view), name="orders_order_cancel"),
            path("<int:object_id>/refund/", view(self.refund_view), name="orders_order_refund"),
            *super().get_urls(),
        ]

    # Each step gets the order, the staff member and the posted data (a note or a reason).
    STEPS = {
        "process": lambda order, user, data: workflow.start_processing(order, user),
        "ship": lambda order, user, data: workflow.ship(order, user),
        "deliver": lambda order, user, data: workflow.deliver(order, user),
        "collect-cash": lambda order, user, data: workflow.collect_cash(order, user),
        "check-payment": lambda order, user, data: workflow.check_payment(order),
        "resolve": lambda order, user, data: workflow.resolve(order, user, data.get("note", "")),
        "flag": lambda order, user, data: workflow.flag(order, user, data.get("reason", "")),
    }

    def _change_url(self, order):
        return reverse("admin:orders_order_change", args=[order.pk])

    def _order_for_change(self, request, object_id):
        order = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_change_permission(request, order):
            raise PermissionDenied
        return order

    def step_view(self, request, object_id, step):
        """One click on the order page: POST only, needs "change" on the order."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        handler = self.STEPS.get(step)
        order = self._order_for_change(request, object_id)
        if handler is None:
            self.message_user(request, "That button doesn't exist.", messages.ERROR)
            return redirect(self._change_url(order))
        try:
            done = handler(order, request.user, request.POST)
        except (InvalidTransition, PaymentError) as error:
            self.message_user(request, str(error), messages.ERROR)
        else:
            self.message_user(request, done, messages.SUCCESS)
        return redirect(self._change_url(order))

    def _page(self, request, order, template, title, **context):
        request.current_app = self.admin_site.name
        return TemplateResponse(
            request,
            template,
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "original": order,
                "title": title,
                "subtitle": None,
                "change_url": self._change_url(order),
                "status_badge": status_badge(order),
                "payment_badge": payment_badge(order),
                "media": self.media,
                **context,
            },
        )

    def cancel_view(self, request, object_id):
        """Asks before cancelling one order, then cancels it (workflow.cancel)."""
        order = self._order_for_change(request, object_id)
        plan = workflow.cancel_plan(order)
        form = CancelForm(request.POST if request.method == "POST" else None)
        if request.method == "POST" and plan.allowed and form.is_valid():
            try:
                done = workflow.cancel(order, request.user, form.cleaned_data["reason"])
            except (InvalidTransition, PaymentError) as error:
                self.message_user(request, str(error), messages.ERROR)
            else:
                self.message_user(request, done, messages.SUCCESS)
            return redirect(self._change_url(order))
        refund_url = ""
        if not workflow.refund_blocker(order) and self.has_refund_permission(request):
            refund_url = reverse("admin:orders_order_refund", args=[order.pk])
        items = list(order.items.all())
        return self._page(
            request,
            order,
            "admin/orders/order/cancel.html",
            f"Cancel order {order.number}?",
            plan=plan,
            form=form,
            items=items,
            refund_url=refund_url,
        )

    def refund_view(self, request, object_id):
        """Refund page: amount (up to what is left) and reason, a confirmation showing what will
        happen, then payments.services.refund_order() through workflow.refund()."""
        order = self._order_for_change(request, object_id)
        if not self.has_refund_permission(request):
            raise PermissionDenied
        blocker = workflow.refund_blocker(order)
        if blocker:
            self.message_user(
                request, f"Order {order.number} can't be refunded: {blocker}", messages.WARNING
            )
            return redirect(self._change_url(order))
        initial = {"refunded_before": order.refunded_amount}
        data = request.POST if request.method == "POST" else None
        form = RefundForm(data, initial=initial, order=order)
        confirming = False
        if request.method == "POST" and form.is_valid():
            if request.POST.get("confirm") == "yes":
                try:
                    done = workflow.refund(
                        order,
                        form.cleaned_data["amount"],
                        by=request.user,
                        reason=form.cleaned_data["reason"],
                        refunded_before=form.cleaned_data["refunded_before"],
                    )
                except PaymentError as error:
                    order.refresh_from_db()
                    if order.refunded_amount != form.cleaned_data["refunded_before"]:
                        # Refunded meanwhile: start again from the new amounts.
                        self.message_user(request, str(error), messages.ERROR)
                        return redirect(reverse("admin:orders_order_refund", args=[order.pk]))
                    form.add_error(None, str(error))
                else:
                    self.message_user(request, done, messages.SUCCESS)
                    return redirect(self._change_url(order))
            else:
                # "Review the refund" shows the confirmation; "Change the amount" goes back.
                confirming = not request.POST.get("edit")
        amount = form.cleaned_data.get("amount") if confirming else None
        title = (
            f"Confirm refund for order {order.number}"
            if confirming
            else (f"Refund order {order.number}")
        )
        return self._page(
            request,
            order,
            "admin/orders/order/refund.html",
            title,
            form=form,
            confirming=confirming,
            amount=amount,
            outcome=workflow.refund_outcome(order, amount) if amount else "",
            full_outcome=workflow.refund_outcome(order, order.refundable_amount),
            partial_outcome=workflow.PARTIAL_REFUND,
        )

    # ----- Bulk actions on the list -----

    def _run(self, request, queryset, step, done_text):
        """Apply `step(order)` to each selected order; report the successes (done_text with
        "{orders}", e.g. "{orders} marked as delivered.") and every skipped order's reason."""
        done, skipped = 0, []
        for order in queryset.order_by("created_at", "pk"):
            try:
                step(order)
            except (InvalidTransition, PaymentError) as error:
                skipped.append(str(error))
            else:
                done += 1
        if done:
            orders = f"{done} order{'s' if done != 1 else ''}"
            self.message_user(request, done_text.format(orders=orders), messages.SUCCESS)
        if skipped:
            shown = format_html_join(
                "", "<li>{}</li>", ((reason,) for reason in skipped[:SKIPPED_SHOWN])
            )
            more = len(skipped) - SKIPPED_SHOWN
            self.message_user(
                request,
                format_html(
                    "{} skipped:<ul class='store-skipped'>{}</ul>{}",
                    f"{len(skipped)} order{'s' if len(skipped) != 1 else ''}",
                    shown,
                    f"and {more} more." if more > 0 else "",
                ),
                messages.WARNING,
            )

    @admin.action(description="Start processing (packing)", permissions=["change"])
    def mark_processing(self, request, queryset):
        self._run(
            request,
            queryset,
            lambda order: workflow.start_processing(order, request.user),
            "{orders} moved to processing.",
        )

    @admin.action(
        description="Mark as shipped (emails the tracking number)", permissions=["change"]
    )
    def mark_shipped(self, request, queryset):
        self._run(
            request,
            queryset,
            lambda order: workflow.ship(order, request.user),
            "{orders} marked as shipped; the customers are being emailed the tracking number.",
        )

    @admin.action(description="Mark as delivered", permissions=["change"])
    def mark_delivered(self, request, queryset):
        self._run(
            request,
            queryset,
            lambda order: workflow.deliver(order, request.user),
            "{orders} marked as delivered.",
        )

    @admin.action(description="Cash on Delivery: cash collected", permissions=["change"])
    def mark_cod_collected(self, request, queryset):
        def collect(order):
            if order.payment_method != PaymentMethod.COD:
                raise InvalidTransition(f"Order {order.number} isn't a Cash on Delivery order.")
            workflow.collect_cash(order, request.user)

        self._run(request, queryset, collect, "Cash recorded as collected for {orders}.")

    def _confirm(self, request, plans, *, action, title, intro, button, **extra):
        """A confirmation page for a bulk action (the pattern of Django's delete_selected): the
        allowed orders are posted back with post=yes; skipped ones are listed with the reason."""
        request.current_app = self.admin_site.name
        allowed = [plan for plan in plans if plan.allowed]
        rows = [
            {"plan": plan, "status": status_badge(plan.order), "payment": payment_badge(plan.order)}
            for plan in plans
        ]
        return TemplateResponse(
            request,
            "admin/orders/order/action_confirmation.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "title": title,
                "subtitle": None,
                "intro": intro,
                "rows": rows,
                "allowed": allowed,
                "action": action,
                "button": button,
                "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
                "media": self.media,
                **extra,
            },
        )

    @admin.action(description="Cancel selected orders…", permissions=["change"])
    def cancel_orders(self, request, queryset):
        orders = list(queryset.prefetch_related("items").order_by("created_at", "pk"))
        if request.POST.get("post") == "yes":
            reason = " ".join(request.POST.get("reason", "").split())[:200]
            return self._run(
                request,
                queryset,
                lambda order: workflow.cancel(order, request.user, reason),
                "{orders} cancelled.",
            )
        plans = [workflow.cancel_plan(order) for order in orders]
        count = sum(plan.allowed for plan in plans)
        return self._confirm(
            request,
            plans,
            action="cancel_orders",
            title="Cancel orders?",
            intro=(
                "Cancelled orders can't be reopened, and customers are not emailed automatically: "
                "let them know yourself. Here is what happens to each one:"
            ),
            button=f"Yes, cancel {count} order{'s' if count != 1 else ''}",
            ask_reason=True,
        )

    @admin.action(description="Refund selected paid orders in full…", permissions=["refund"])
    def refund_full(self, request, queryset):
        orders = list(queryset.prefetch_related("items").order_by("created_at", "pk"))
        if request.POST.get("post") == "yes":
            reason = " ".join(request.POST.get("reason", "").split())[:200]
            reason = reason or "Refunded in full from the order list"

            def refund_in_full(order):
                blocker = workflow.refund_blocker(order)
                if blocker:
                    raise InvalidTransition(f"Order {order.number} can't be refunded: {blocker}")
                refund_order(order, None, by=request.user, reason=reason)

            return self._run(
                request, queryset, refund_in_full, "{orders} refunded in full through Razorpay."
            )
        plans = []
        total = Decimal("0.00")
        for order in orders:
            blocker = workflow.refund_blocker(order)
            if blocker:
                plans.append(workflow.Plan(order, False, blocker))
                continue
            balance = order.refundable_amount
            total += balance
            plans.append(
                workflow.Plan(
                    order, True, f"{rupee(balance)} back. {workflow.refund_outcome(order, balance)}"
                )
            )
        count = sum(plan.allowed for plan in plans)
        return self._confirm(
            request,
            plans,
            action="refund_full",
            title="Refund orders in full?",
            intro=(
                f"Razorpay will send {rupee(total)} back to {count} customer"
                f"{'s' if count != 1 else ''}. This can't be undone."
            ),
            button=f"Yes, refund {rupee(total)}",
            ask_reason=True,
            total=total,
        )

    @admin.action(
        description="Download selected orders as a spreadsheet (CSV)", permissions=["view"]
    )
    def export_csv(self, request, queryset):
        """UTF-8 with a byte order mark, so Excel shows ₹ and Indian-language names correctly.
        https://docs.djangoproject.com/en/5.2/howto/outputting-csv/"""
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        stamp = timezone.localdate().isoformat()
        response["Content-Disposition"] = f'attachment; filename="orders-{stamp}.csv"'
        response.write("\ufeff")  # the byte order mark
        writer = csv.writer(response)
        writer.writerow(CSV_COLUMNS)
        for order in queryset.prefetch_related("items").order_by("created_at", "pk"):
            writer.writerow(csv_row(order))
        return response

    @admin.action(description="Email the order confirmation again", permissions=["change"])
    def resend_confirmation_email(self, request, queryset):
        def resend(order):
            if not order.has_invoice:
                raise InvalidTransition(
                    f"Order {order.number} is {order.get_status_display().lower()}, so there is "
                    "no confirmation to send."
                )
            if not send_order_confirmation(order.pk):
                raise InvalidTransition(
                    f"The email for order {order.number} couldn't be sent (see the server log)."
                )

        self._run(request, queryset, resend, "Confirmation emailed again for {orders}.")


CSV_COLUMNS = [
    "Order",
    "Placed on",
    "Status",
    "Payment method",
    "Payment status",
    "Customer",
    "Mobile",
    "Email",
    "Address",
    "Items",
    "Jars",
    "Items total",
    "Discount",
    "Coupon",
    "Delivery",
    "COD charge",
    "Total",
    "Refunded",
    "Courier",
    "Tracking number",
    "Delivery instructions",
    "Razorpay payment id",
]


def csv_text(value):
    """Text for a spreadsheet cell; one that would start a formula gets a leading apostrophe."""
    text = " ".join(str(value or "").split())
    return f"'{text}" if text.startswith(FORMULA_START) else text


def csv_row(order):
    items = list(order.items.all())
    address = ", ".join(
        part
        for part in (order.line1, order.line2, order.city, f"{order.state_name} {order.pincode}")
        if part
    )
    lines = "; ".join(f"{item.product_name} ({item.size_label})×{item.quantity}" for item in items)
    return [
        order.number,
        timezone.localtime(order.created_at).strftime("%Y-%m-%d %H:%M"),
        order.get_status_display(),
        order.get_payment_method_display(),
        order.get_payment_status_display(),
        csv_text(order.full_name),
        csv_text(order.phone),
        csv_text(order.email),
        csv_text(address),
        csv_text(lines),
        sum(item.quantity for item in items),
        order.subtotal,
        order.discount_amount,
        csv_text(order.coupon_code),
        order.shipping_charge,
        order.cod_charge,
        order.total,
        order.refunded_amount,
        csv_text(order.tracking_courier),
        csv_text(order.tracking_number),
        csv_text(order.customer_note),
        order.razorpay_payment_id,
    ]
