"""Orders: a frozen copy of what was bought, for how much and where it goes (PLAN.md data model).

An order never reads prices from the catalogue again: names, sizes, prices and totals are copied
when it is placed. Order.status changes only in orders/services.py (transition() logs every
change in OrderStatusLog). Money is DecimalField(max_digits=10, decimal_places=2).
Choices: https://docs.djangoproject.com/en/5.2/ref/models/fields/#enumeration-types
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse

from core.templatetags.phone import format_phone

from .constants import INDIAN_STATES

ZERO = Decimal("0.00")


class PaymentMethod(models.TextChoices):
    RAZORPAY = "razorpay", "Online payment"
    COD = "cod", "Cash on Delivery"
    NONE = "none", "No payment due"  # only for a ₹0 total


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "Awaiting payment"
    PAID = "paid", "Paid"
    FAILED = "failed", "Payment failed"
    REFUNDED = "refunded", "Refunded"
    COD_PENDING = "cod_pending", "To be paid on delivery"
    COD_COLLECTED = "cod_collected", "Paid on delivery"


class OrderStatus(models.TextChoices):
    PENDING_PAYMENT = "pending_payment", "Awaiting payment"
    CONFIRMED = "confirmed", "Confirmed"
    PROCESSING = "processing", "Processing"
    SHIPPED = "shipped", "Shipped"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"


class Order(models.Model):
    PaymentMethod = PaymentMethod
    PaymentStatus = PaymentStatus
    Status = OrderStatus

    # NULL until services.create_order_from_cart() sets "PKL-" + the zero-padded id right after the
    # insert (NULLs never clash in a unique index): https://docs.djangoproject.com/en/5.2/ref/models/fields/#null
    number = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    # The secret in the customer's order link (no account needed): /orders/<number>/<token>/
    access_token = models.UUIDField(default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="orders",
    )

    full_name = models.CharField(max_length=100)
    email = models.EmailField()
    phone = models.CharField("mobile number", max_length=10, help_text="10 digits, no +91.")
    line1 = models.CharField("flat, house no., building", max_length=200)
    line2 = models.CharField("area, street, landmark", max_length=200, blank=True)
    city = models.CharField("town / city", max_length=100)
    state = models.CharField(max_length=2, choices=INDIAN_STATES)
    pincode = models.CharField("PIN code", max_length=6)

    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    coupon_code = models.CharField(
        max_length=30, blank=True, help_text="Set only when the coupon gave a discount."
    )
    shipping_charge = models.DecimalField("delivery", max_digits=10, decimal_places=2, default=ZERO)
    cod_charge = models.DecimalField("COD charge", max_digits=10, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=10, decimal_places=2)

    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    payment_status = models.CharField(
        max_length=15, choices=PaymentStatus.choices, default=PaymentStatus.PENDING
    )
    status = models.CharField(
        max_length=20, choices=OrderStatus.choices, default=OrderStatus.PENDING_PAYMENT
    )

    # Phase 5 looks orders up by these two ids (callback and webhook).
    razorpay_order_id = models.CharField(max_length=40, blank=True, db_index=True)
    razorpay_payment_id = models.CharField(max_length=40, blank=True, db_index=True)
    razorpay_refund_id = models.CharField(max_length=40, blank=True)
    refunded_amount = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)

    tracking_courier = models.CharField(max_length=100, blank=True)
    tracking_number = models.CharField(max_length=100, blank=True)
    customer_note = models.TextField("delivery instructions", max_length=500, blank=True)
    whatsapp_updates = models.BooleanField(
        "order updates on WhatsApp",
        default=False,
        help_text="The customer ticked “Send me order updates on WhatsApp” at checkout.",
    )
    whatsapp_opted_in_at = models.DateTimeField(
        "WhatsApp updates asked for at", null=True, blank=True
    )
    admin_note = models.TextField(blank=True, help_text="Only visible to staff.")
    needs_attention = models.BooleanField(
        default=False, help_text="Set when something needs a person, e.g. stock ran short."
    )
    stock_deducted = models.BooleanField(default=False, editable=False)
    # The cart the order came from. A plain number, not a foreign key: the cart may be gone by the
    # time a webhook confirms the payment, and services.mark_paid() then simply skips the clean-up.
    source_cart_id = models.PositiveBigIntegerField(
        null=True, blank=True, editable=False, db_index=True
    )
    # The checkout page's fingerprint of the lines and totals this order was placed for. Submitting
    # the same online checkout again (a second click, or Back and submit) reuses this order while
    # it is unpaid, instead of creating a second order for one payment.
    checkout_key = models.CharField(max_length=64, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    shipped_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        # Refunds send money back through Razorpay, so they need their own permission on top of
        # "change" (superusers have every permission). The admin checks it as "orders.refund_order"
        # (OrderAdmin.has_refund_permission): https://docs.djangoproject.com/en/5.2/ref/models/options/#permissions
        permissions = [("refund_order", "Can refund orders through Razorpay")]
        constraints = [
            # One Razorpay payment pays for one order (a forged or mistaken report can't confirm a
            # second order with it). Empty means "no payment yet", so it is left out:
            # https://docs.djangoproject.com/en/5.2/ref/models/constraints/#condition
            models.UniqueConstraint(
                fields=["razorpay_payment_id"],
                condition=~models.Q(razorpay_payment_id=""),
                name="unique_razorpay_payment_id",
            ),
        ]

    def __str__(self):
        return self.number or f"Order #{self.pk}"

    def get_absolute_url(self):
        """The customer's order page; the token in it is the only key needed."""
        return reverse("orders:detail", kwargs=self._url_kwargs())

    def _url_kwargs(self):
        return {"number": self.number, "token": self.access_token}

    def get_pay_url(self):
        return reverse("orders:pay", kwargs=self._url_kwargs())

    def get_invoice_url(self):
        return reverse("orders:invoice", kwargs=self._url_kwargs())

    @property
    def is_paid(self):
        """Money received: paid online (or nothing was due), or cash collected on delivery."""
        return self.payment_status in {PaymentStatus.PAID, PaymentStatus.COD_COLLECTED}

    @property
    def is_cod(self):
        return self.payment_method == PaymentMethod.COD

    @property
    def refundable_amount(self):
        """What can still be refunded online: the total less the refunds so far, never below 0."""
        return max(self.total - self.refunded_amount, ZERO)

    @property
    def can_retry_payment(self):
        """An online order still waiting for its payment (also after a failed attempt), unless a
        payment is being confirmed (is_payment_held)."""
        return (
            self.payment_method == PaymentMethod.RAZORPAY
            and self.status == OrderStatus.PENDING_PAYMENT
            and not self.razorpay_payment_id
        )

    @property
    def is_payment_held(self):
        """A payment came back from Checkout but Razorpay hasn't confirmed it yet (held for a
        person, payments.services.confirm_checkout_payment): the order waits, the customer must
        not pay again, and the webhook confirms it once Razorpay does."""
        return (
            self.payment_method == PaymentMethod.RAZORPAY
            and self.status == OrderStatus.PENDING_PAYMENT
            and bool(self.razorpay_payment_id)
        )

    @property
    def has_invoice(self):
        """Confirmed orders get an invoice; one waiting for payment or cancelled does not."""
        return self.status not in {OrderStatus.PENDING_PAYMENT, OrderStatus.CANCELLED}

    @property
    def first_name(self):
        return self.full_name.split()[0] if self.full_name.split() else ""

    @property
    def state_name(self):
        return self.get_state_display()

    @property
    def phone_display(self):
        """ "+91 98765 43210" (templates use the same {{ value|phone }} filter)."""
        return format_phone(self.phone)

    @property
    def shipping_address_lines(self):
        """The address as printed on a parcel: name, street lines, then town, state and PIN."""
        lines = [self.full_name, self.line1]
        if self.line2:
            lines.append(self.line2)
        lines.append(f"{self.city}, {self.state_name} {self.pincode}")
        return lines

    @property
    def payment_summary(self):
        """The payment in plain words, for the order page, invoice and emails."""
        method, status = self.payment_method, self.payment_status
        if status == PaymentStatus.REFUNDED:
            return "Refunded"
        if method == PaymentMethod.NONE:
            return "No payment due"
        if method == PaymentMethod.COD:
            if status == PaymentStatus.COD_COLLECTED:
                return "Cash on Delivery · paid"
            return "Cash on Delivery · pay when your order arrives"
        if status == PaymentStatus.PAID:
            return "Paid online"
        if self.is_payment_held:
            return "Online payment · being confirmed"
        if status == PaymentStatus.FAILED:
            return "Online payment · last attempt failed"
        return "Online payment · awaiting payment"


class OrderItem(models.Model):
    """One line of an order, copied from the cart when the order was placed."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # Kept for stock and photos; NULL once the size is deleted. The copied fields below stay.
    variant = models.ForeignKey(
        "catalog.Variant",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="order_items",
    )
    product_name = models.CharField(max_length=150)
    size_label = models.CharField(max_length=50)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    line_total = models.DecimalField(max_digits=10, decimal_places=2)
    # Jars actually taken from stock by services.deduct_stock() (less than `quantity` when stock ran
    # short); services.restock() puts back exactly this many and sets it to 0.
    deducted_quantity = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="order_item_quantity_at_least_1"
            ),
        ]

    def __str__(self):
        return f"{self.quantity} × {self.product_name} ({self.size_label})"


class OrderStatusLog(models.Model):
    """Every status an order has had, and events that changed no status (cash collected, refunds,
    flags): who, when, and why. Written by orders.services only."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_logs")
    from_status = models.CharField(max_length=20, choices=OrderStatus.choices, blank=True)
    to_status = models.CharField(max_length=20, choices=OrderStatus.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="order_status_changes",
    )
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = "status change"

    def __str__(self):
        if self.is_event:
            return f"{self.order}: {self.note}"
        before = self.get_from_status_display() or "New"
        return f"{self.order}: {before} → {self.get_to_status_display()}"

    @property
    def is_event(self):
        """Something that happened without a status change (cash collected, a refund, a flag):
        orders.services writes these with from_status == to_status; transition() never does."""
        return self.from_status == self.to_status
