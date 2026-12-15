"""The order lifecycle: placing orders, stock, payments and status changes.

This is the only module that writes Order.status (transition() logs every change). Totals come
from cart.services.compute_totals(), never from arithmetic here.

Locks are taken inside transaction.atomic() with select_for_update(), always in this order so two
requests can never wait on each other in a circle: order rows, the sizes (Variant, by pk), the
coupon, then the cart lines and the cart (cart.services.remove_ordered_items).
https://docs.djangoproject.com/en/5.2/ref/models/querysets/#select-for-update
Stock and coupon counts change with F() in the UPDATE itself, one UPDATE for all sizes (Case/When):
https://docs.djangoproject.com/en/5.2/ref/models/expressions/#f-expressions
https://docs.djangoproject.com/en/5.2/ref/models/conditional-expressions/#conditional-update
Emails are queued with transaction.on_commit(functools.partial(...)), so nothing is sent for a
transaction that rolls back: https://docs.djangoproject.com/en/5.2/topics/db/transactions/#performing-actions-after-commit

payments.services (Phase 5) wires Razorpay to mark_paid(), mark_payment_failed() and
record_refund(); Phase 7's admin actions call transition(), restock(), mark_cod_collected() and,
for refunds, payments.services.refund_order().
"""

import hashlib
import logging
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Case, F, PositiveIntegerField, When
from django.utils import timezone

from cart.models import Cart, CartItem, Coupon
from cart.services import (
    billable_lines,
    compute_totals,
    describe,
    line_issue,
    remove_ordered_items,
)
from catalog.models import Variant
from catalog.templatetags.money import rupee
from core.models import SiteConfig

from . import customer_updates
from .models import (
    ZERO,
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusLog,
    PaymentMethod,
    PaymentStatus,
)

logger = logging.getLogger(__name__)

ALLOWED_TRANSITIONS = {
    OrderStatus.PENDING_PAYMENT: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED},
    OrderStatus.CONFIRMED: {OrderStatus.PROCESSING, OrderStatus.SHIPPED, OrderStatus.CANCELLED},
    OrderStatus.PROCESSING: {OrderStatus.SHIPPED, OrderStatus.CANCELLED},
    OrderStatus.SHIPPED: {OrderStatus.DELIVERED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}

# An online order that can still be paid, reused or expired: waiting, and no payment on record.
UNPAID_ONLINE = {
    "status": OrderStatus.PENDING_PAYMENT,
    "payment_method": PaymentMethod.RAZORPAY,
    "payment_status__in": [PaymentStatus.PENDING, PaymentStatus.FAILED],
    "razorpay_payment_id": "",
}
# What the customer types at checkout; a reused unpaid order takes the latest values.
CONTACT_FIELDS = (
    "full_name",
    "email",
    "phone",
    "line1",
    "line2",
    "city",
    "state",
    "pincode",
    "customer_note",
)


# ---------- Errors (str(error) is a sentence for people) ----------


class OrderError(Exception):
    """An order operation that can't go ahead."""


class InvalidTransition(OrderError):
    """The order can't move to that status from the one it is in."""


class CheckoutError(OrderError):
    """The checkout can't be completed as submitted."""


class CartEmpty(CheckoutError):
    """Nothing left to order (for example, the same checkout already went through)."""


class TotalsChanged(CheckoutError):
    """What the customer saw at checkout is no longer what they would pay; nothing was saved."""


class OutOfStock(CheckoutError):
    """A cart line can't be sold in full right now. `available` is how many jars are left."""

    def __init__(self, variant, available, kind="short"):
        self.variant = variant
        self.available = available
        self.kind = kind
        name = describe(variant)
        if kind == "unavailable":
            message = f"Sorry, {name} is no longer available. Please remove it from your cart."
        elif available <= 0:
            message = f"Sorry, {name} has just sold out. Please remove it from your cart."
        else:
            message = (
                f"Sorry, we only have {available} of {name} left. "
                "Please update your cart to continue."
            )
        super().__init__(message)


def status_label(status):
    """ "Awaiting payment" for "pending_payment"; an unknown value comes back as it is."""
    try:
        return OrderStatus(status).label
    except ValueError:
        return repr(status)


# ---------- What checkout would charge ----------


@dataclass(frozen=True)
class Quote:
    """The totals checkout offers for the cart right now: {payment method: Totals}, and a key
    for each method.

    With nothing to pay (e.g. a 100% coupon and free delivery) the only method is "none" and the
    checkout page hides the payment choice. keys[method] is a short fingerprint of the lines, their
    prices and that method's totals; the page posts back the key of the method chosen, so an order
    is only placed for the amounts the customer saw, and a change to another method's charges
    (say, the COD charge) doesn't stop someone paying online.
    """

    totals: dict
    keys: dict

    @property
    def is_free(self):
        return PaymentMethod.NONE in self.totals

    @property
    def methods(self):
        return list(self.totals)


def offered_payment_methods(config):
    """Online payment always; Cash on Delivery when SiteConfig.cod_enabled."""
    methods = [PaymentMethod.RAZORPAY]
    if config.cod_enabled:
        methods.append(PaymentMethod.COD)
    return methods


def quote_checkout(lines, coupon, config):
    """compute_totals() for each payment method on offer (lines from billable_lines())."""
    online = compute_totals(lines, coupon, PaymentMethod.RAZORPAY, config)
    if online.total <= 0:
        totals = {PaymentMethod.NONE: online}
    else:
        totals = {method: online for method in offered_payment_methods(config)}
        if PaymentMethod.COD in totals:
            totals[PaymentMethod.COD] = compute_totals(lines, coupon, PaymentMethod.COD, config)
    keys = {method: _quote_key(lines, method, amounts) for method, amounts in totals.items()}
    return Quote(totals=totals, keys=keys)


def _quote_key(lines, method, amounts):
    parts = [f"{line.item.variant_id}x{line.quantity}@{line.item.variant.price}" for line in lines]
    parts.append(
        f"{str(method)}:{amounts.subtotal}-{amounts.discount}({amounts.coupon_code})"
        f"+{amounts.shipping}+{amounts.cod_charge}={amounts.total}"
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:20]


# ---------- Placing an order ----------


def create_order_from_cart(cart, data, user=None, *, config=None, expected_key=None):
    """Turn the cart into an order and return it.

    data: CheckoutForm.cleaned_data (contact, address, customer_note and, unless nothing is due,
    payment_method). user: the customer, or None / an anonymous user for a guest.
    expected_key: the Quote.keys[method] the checkout page showed for the chosen method. When
    those totals have changed since (a price, the coupon, the cart, a charge), TotalsChanged is
    raised and nothing is saved.

    In one transaction: the cart's sizes are locked and checked (OutOfStock unless every line can
    be sold in full), the coupon is locked and re-checked with fresh counts, the order is written
    with a copy of every name, size and price, and its number set to PKL-00001 style. Cash on
    Delivery and ₹0 orders are confirmed at once (stock deducted, coupon use counted, the items
    taken out of the cart, emails queued). Online orders wait in pending_payment with stock, coupon
    and cart untouched until mark_paid(); submitting the same online checkout again (same cart,
    same key) returns that unpaid order with the latest contact details instead of a new one.
    """
    config = config if config is not None else SiteConfig.get()
    customer = user if user is not None and user.is_authenticated else None
    online = data.get("payment_method") == PaymentMethod.RAZORPAY
    with transaction.atomic():
        # Order rows come first in the lock order: the unpaid online orders of this cart, one of
        # which may be reused.
        candidates = []
        if online:
            candidates = list(
                Order.objects.select_for_update()
                .filter(source_cart_id=cart.pk, **UNPAID_ONLINE)
                .order_by("-pk")
            )
        variant_ids = set(
            CartItem.objects.filter(cart_id=cart.pk).values_list("variant_id", flat=True)
        )
        if not variant_ids:
            raise CartEmpty("Your cart is empty.")
        variants = {
            variant.pk: variant
            for variant in Variant.objects.select_for_update(of=("self",))
            .select_related("product__category")
            .filter(pk__in=variant_ids)
            .order_by("pk")
        }
        # Read the lines again now that the sizes are locked: a checkout of this same cart that
        # finished while we waited (a second click on "Place order") has taken its lines out.
        items = list(CartItem.objects.filter(cart_id=cart.pk).order_by("pk"))
        if not items:
            raise CartEmpty("Your cart is empty.")
        if any(item.variant_id not in variants for item in items):
            raise TotalsChanged("Your cart changed while we were placing your order.")
        for item in items:
            item.variant = variants[item.variant_id]
            issue = line_issue(item)
            if issue is not None:
                raise OutOfStock(item.variant, issue.available, issue.kind)

        coupon_id = Cart.objects.filter(pk=cart.pk).values_list("coupon_id", flat=True).first()
        coupon = (
            Coupon.objects.select_for_update().filter(pk=coupon_id).first() if coupon_id else None
        )
        lines = billable_lines(items)
        quote = quote_checkout(lines, coupon, config)
        method = PaymentMethod.NONE if quote.is_free else data.get("payment_method")
        totals = quote.totals.get(method)
        if totals is None:
            raise CheckoutError("Please choose how you'd like to pay.")
        key = quote.keys[method]
        if expected_key is not None and expected_key != key:
            raise TotalsChanged("Your order total has changed since you opened checkout.")
        if method == PaymentMethod.RAZORPAY:
            reused = _reuse_unpaid_order(cart, candidates, key, data, customer)
            if reused is not None:
                return reused
        order = _save_order(cart, data, customer, method, totals, lines, key)
    return order


def _reuse_unpaid_order(cart, candidates, key, data, customer):
    """The newest unpaid online order of this cart placed for the same totals, updated with the
    contact details just submitted (it is unpaid, so they may still change), or None."""
    order = next((candidate for candidate in candidates if candidate.checkout_key == key), None)
    if order is None:
        # Placed by a click that finished while this one waited for the sizes' locks: return it
        # as it is (it isn't locked here, and the details came from the same page).
        return (
            Order.objects.filter(source_cart_id=cart.pk, checkout_key=key, **UNPAID_ONLINE)
            .order_by("-pk")
            .first()
        )
    for name in CONTACT_FIELDS:
        setattr(order, name, data.get(name, ""))
    fields = list(CONTACT_FIELDS)
    wants_whatsapp = bool(data.get("whatsapp_updates"))
    if wants_whatsapp != order.whatsapp_updates:
        order.whatsapp_updates = wants_whatsapp
        order.whatsapp_opted_in_at = timezone.now() if wants_whatsapp else None
        fields += ["whatsapp_updates", "whatsapp_opted_in_at"]
    if customer is not None and order.user_id is None:
        order.user = customer
        fields.append("user")
    order.save(update_fields=fields)
    return order


def _save_order(cart, data, customer, method, totals, lines, key):
    if method == PaymentMethod.RAZORPAY:
        status, payment_status = OrderStatus.PENDING_PAYMENT, PaymentStatus.PENDING
        note = "Order placed, awaiting payment"
    elif method == PaymentMethod.COD:
        status, payment_status = OrderStatus.CONFIRMED, PaymentStatus.COD_PENDING
        note = "Order placed (Cash on Delivery)"
    else:
        status, payment_status = OrderStatus.CONFIRMED, PaymentStatus.PAID
        note = "Order placed. No payment due"
    order = Order.objects.create(
        user=customer,
        **{name: data.get(name, "") for name in CONTACT_FIELDS},
        subtotal=totals.subtotal,
        discount_amount=totals.discount,
        # Only a coupon that took something off is recorded (and counted).
        coupon_code=totals.coupon_code if totals.discount > 0 else "",
        shipping_charge=totals.shipping,
        cod_charge=totals.cod_charge,
        total=totals.total,
        payment_method=method,
        payment_status=payment_status,
        status=status,
        paid_at=timezone.now() if payment_status == PaymentStatus.PAID else None,
        source_cart_id=cart.pk,
        checkout_key=key,
        whatsapp_updates=bool(data.get("whatsapp_updates")),
        whatsapp_opted_in_at=timezone.now() if data.get("whatsapp_updates") else None,
    )
    order.number = f"PKL-{order.pk:05d}"
    order.save(update_fields=["number"])
    OrderItem.objects.bulk_create(
        [
            OrderItem(
                order=order,
                variant=line.item.variant,
                product_name=line.item.variant.product.name,
                size_label=line.item.variant.size_label,
                unit_price=line.item.variant.price,
                quantity=line.quantity,
                line_total=line.line_total,
            )
            for line in lines
        ]
    )
    _log(order, "", status, None, note)
    if status == OrderStatus.CONFIRMED:
        _confirmed(order)
    return order


def _confirmed(order):
    """What confirming an order sets off: stock, the coupon count, the cart, and telling the
    customer and the store (orders.customer_updates: emails, and WhatsApp when asked for)."""
    deduct_stock(order)
    if order.coupon_code:
        coupons = Coupon.objects.filter(code=order.coupon_code)
        coupons.update(used_count=F("used_count") + 1)
        # Online orders don't reserve a use while unpaid: two of them may both get the last one.
        if coupons.filter(usage_limit__isnull=False, used_count__gt=F("usage_limit")).exists():
            _flag(order, f"Coupon {order.coupon_code} usage limit exceeded.")
    remove_ordered_items(order.source_cart_id, order)
    customer_updates.order_confirmed(order)


# ---------- Stock ----------


def _change_stock(changes):
    """Add {variant_id: jars} (negative to take) to the stock of those sizes in one UPDATE."""
    changes = {pk: jars for pk, jars in changes.items() if jars}
    if changes:
        Variant.objects.filter(pk__in=changes).update(
            stock=Case(
                *[When(pk=pk, then=F("stock") + jars) for pk, jars in changes.items()],
                default=F("stock"),
                output_field=PositiveIntegerField(),
            )
        )


def deduct_stock(order):
    """Take the order's jars out of stock, once (Order.stock_deducted). True when it did.

    Each line records what it actually took in OrderItem.deducted_quantity. A size with too
    little left gives what it has (its stock goes to 0) and the order is flagged (needs_attention
    and a line in admin_note): a paid order is never lost, the owner makes another jar (PLAN.md
    "Stock"). Sizes are locked by pk and updated in one statement.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.stock_deducted:
            order.stock_deducted = True
            return False
        items = list(locked.items.exclude(variant=None).order_by("pk"))
        left = {
            variant.pk: variant.stock
            for variant in Variant.objects.select_for_update()
            .filter(pk__in={item.variant_id for item in items})
            .order_by("pk")
        }
        taken, short = {}, []
        for item in items:
            if item.variant_id not in left:
                continue
            jars = min(item.quantity, left[item.variant_id])
            if jars < item.quantity:
                short.append(
                    f"Short of stock: {item.product_name} ({item.size_label}) needed "
                    f"{item.quantity}, only {left[item.variant_id]} left."
                )
            left[item.variant_id] -= jars
            taken[item.variant_id] = taken.get(item.variant_id, 0) - jars
            item.deducted_quantity = jars
        _change_stock(taken)
        OrderItem.objects.bulk_update(items, ["deducted_quantity"])
        locked.stock_deducted = True
        fields = ["stock_deducted"]
        if short:
            locked.needs_attention = True
            locked.admin_note = _with_note(locked.admin_note, *short)
            fields += ["needs_attention", "admin_note"]
        locked.save(update_fields=fields)
    _copy(locked, order, fields)
    return True


def restock(order):
    """Put back exactly the jars deduct_stock() took (OrderItem.deducted_quantity), once. True
    when it did. Used when a stock-deducted order is cancelled."""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not locked.stock_deducted:
            order.stock_deducted = False
            return False
        items = list(locked.items.exclude(variant=None).filter(deducted_quantity__gt=0))
        returned = {}
        for item in items:
            returned[item.variant_id] = returned.get(item.variant_id, 0) + item.deducted_quantity
        # Lock the sizes in pk order before changing them, like everywhere else.
        list(Variant.objects.select_for_update().filter(pk__in=returned).order_by("pk"))
        _change_stock(returned)
        locked.items.update(deducted_quantity=0)
        locked.stock_deducted = False
        locked.save(update_fields=["stock_deducted"])
    order.stock_deducted = False
    return True


# ---------- Status ----------


def transition(order, new_status, by=None, note=""):
    """Move the order to `new_status` and log it. The only way Order.status changes.

    Checks ALLOWED_TRANSITIONS against the status in the database (row locked), so a stale copy
    can't skip a step; raises InvalidTransition otherwise (also for a status that doesn't exist).
    Sets shipped_at / delivered_at, writes an OrderStatusLog row (changed_by = `by` when it is a
    signed-in user) and tells the customer (orders.customer_updates) when the order ships, or is
    cancelled after it was confirmed (an unpaid online order that expires tells nobody). Returns
    the order.
    """
    if new_status not in OrderStatus.values:
        raise InvalidTransition(f"{new_status!r} is not an order status.")
    with transaction.atomic():
        current = Order.objects.select_for_update().only("status").get(pk=order.pk).status
        if new_status not in ALLOWED_TRANSITIONS.get(current, set()):
            raise InvalidTransition(
                f"Order {order.number} can't go from {status_label(current)} "
                f"to {status_label(new_status)}."
            )
        now = timezone.now()
        order.status = new_status
        fields = ["status"]
        if new_status == OrderStatus.SHIPPED and order.shipped_at is None:
            order.shipped_at = now
            fields.append("shipped_at")
        if new_status == OrderStatus.DELIVERED and order.delivered_at is None:
            order.delivered_at = now
            fields.append("delivered_at")
        order.save(update_fields=fields)
        _log(order, current, new_status, by, note)
        if new_status == OrderStatus.SHIPPED:
            customer_updates.order_shipped(order)
        elif new_status == OrderStatus.CANCELLED and current in {
            OrderStatus.CONFIRMED,
            OrderStatus.PROCESSING,
        }:
            customer_updates.order_cancelled(order)
    return order


def _log(order, from_status, to_status, by, note):
    OrderStatusLog.objects.create(
        order=order,
        from_status=from_status or "",
        to_status=to_status,
        changed_by=by if getattr(by, "is_authenticated", False) else None,
        note=note[:255],
    )


def expire_unpaid_order(order, note="Payment not received", by=None):
    """Cancel an online order that is still waiting for its payment. True when it did.

    Checked again under the row lock, so an order paid a moment ago is left alone. `by`: the
    staff user who cancelled it from the admin (None for the expiry command).
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not Order.objects.filter(pk=locked.pk, **UNPAID_ONLINE).exists():
            return False
        transition(locked, OrderStatus.CANCELLED, by=by, note=note)
    return True


# ---------- Payments ----------


def mark_paid(order, payment_id, source):
    """Record a captured online payment and confirm the order, exactly once. Returns the order.

    Both the checkout callback and the webhook (Phase 5) call this; whichever comes second finds
    payment_status "paid" and changes nothing. Confirming deducts stock (flagging a shortage),
    counts the coupon use (flagging a usage limit passed by another unpaid order meanwhile), takes
    the ordered items out of the cart the order came from and queues the confirmation and owner
    emails after the commit. `source` ("checkout", "webhook") goes into the status log. A payment
    for an order no longer waiting for one (cancelled meanwhile) is still recorded, and the order
    is flagged for a person to refund it (or to place a new order for the customer). A payment id
    already recorded on another
    order confirms nothing: this order is flagged instead.
    """
    payment_id = payment_id or ""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        elsewhere = _order_with_payment(payment_id, locked)
        if elsewhere:
            # One payment pays for one order (also a database constraint): a report naming a
            # payment another order already has is only noted.
            line = (
                f"Payment {payment_id} ({source}) is already recorded on order {elsewhere}, so it "
                "was not recorded here. Check the Razorpay dashboard."
            )
            if line not in locked.admin_note:
                _flag(locked, line)
        elif locked.payment_status in {PaymentStatus.PAID, PaymentStatus.REFUNDED}:
            other = payment_id and payment_id != locked.razorpay_payment_id
            if other and locked.razorpay_payment_id and payment_id not in locked.admin_note:
                _flag(locked, f"Another payment {payment_id} arrived via {source}; refund it.")
        else:
            locked.payment_status = PaymentStatus.PAID
            locked.razorpay_payment_id = payment_id or locked.razorpay_payment_id
            locked.paid_at = timezone.now()
            locked.save(update_fields=["payment_status", "razorpay_payment_id", "paid_at"])
            if locked.status == OrderStatus.PENDING_PAYMENT:
                transition(locked, OrderStatus.CONFIRMED, by=None, note=f"Paid via {source}")
                _confirmed(locked)
            else:
                logger.warning("Payment %s arrived for %s (%s).", payment_id, locked, locked.status)
                _flag(
                    locked,
                    f"Payment {payment_id} arrived via {source} while the order was "
                    f"{locked.get_status_display().lower()}. Refund the payment, or contact the "
                    "customer and place a new order for them.",
                )
    order.refresh_from_db()
    return order


def hold_payment(order, payment_id, reason):
    """Keep an online order waiting while a payment Checkout reported is confirmed with Razorpay.
    Returns the order.

    For a payment whose signature checked out but which Razorpay wouldn't vouch for (it answered
    that it doesn't know the payment, or the payment isn't captured). The payment id is recorded
    on the order unless another order has it: the order is then held (Order.is_payment_held), so
    checkout doesn't reuse it, the expiry command leaves it and the pay buttons are hidden. The
    order is flagged with `reason` for a person. Nothing is paid, no stock moves and no email is
    sent; when Razorpay reports the payment captured, mark_paid() confirms it as usual. Only an
    order still waiting for its payment is held.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        waiting = locked.status == OrderStatus.PENDING_PAYMENT and locked.payment_status in {
            PaymentStatus.PENDING,
            PaymentStatus.FAILED,
        }
        if waiting:
            if not locked.razorpay_payment_id and not _order_with_payment(payment_id, locked):
                locked.razorpay_payment_id = payment_id
                locked.save(update_fields=["razorpay_payment_id"])
            line = f"Payment {payment_id} held, not marked paid: {reason}"
            if line not in locked.admin_note:
                _flag(locked, line)
    order.refresh_from_db()
    return order


def record_refund_before_payment(order, payment_id, refund_id, refunded):
    """A payment Razorpay refunded in full before it was recorded here (its refund.processed
    arrived ahead of payment.captured, or it was refunded straight away). Returns the order.

    The payment and the refund (`refunded` rupees) are recorded with payment_status "refunded",
    and an order still waiting for its payment is cancelled ("Payment refunded before
    confirmation"): no confirmation emails, no stock change. mark_paid() then leaves it alone, so
    a later payment.captured changes nothing.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.payment_status in {PaymentStatus.PAID, PaymentStatus.REFUNDED}:
            return order  # recorded meanwhile: record_refund() is the path for it
        fields = ["payment_status", "refunded_amount", "razorpay_refund_id", "admin_note"]
        if payment_id != locked.razorpay_payment_id and not _order_with_payment(payment_id, locked):
            locked.razorpay_payment_id = payment_id
            fields.append("razorpay_payment_id")
        locked.payment_status = PaymentStatus.REFUNDED
        locked.refunded_amount = refunded
        locked.razorpay_refund_id = refund_id
        locked.admin_note = _with_note(
            locked.admin_note,
            f"Payment {payment_id} was refunded in full ({refund_id}, {rupee(refunded)}) before "
            "it was confirmed here.",
        )
        locked.save(update_fields=fields)
        if locked.status == OrderStatus.PENDING_PAYMENT:
            transition(
                locked,
                OrderStatus.CANCELLED,
                by=None,
                note=f"Payment refunded before confirmation ({refund_id})",
            )
        customer_updates.order_refunded(locked, refunded, refund_id)
    order.refresh_from_db()
    return order


def mark_payment_failed(order, reason=""):
    """Note a failed online payment attempt. Returns the order.

    The order stays pending_payment so the customer can try again; an order that is paid,
    refunded or no longer waiting for payment is never changed.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        waiting = locked.status == OrderStatus.PENDING_PAYMENT and locked.payment_status in {
            PaymentStatus.PENDING,
            PaymentStatus.FAILED,
        }
        if waiting:
            locked.payment_status = PaymentStatus.FAILED
            reason = " ".join(str(reason).split())
            locked.admin_note = _with_note(
                locked.admin_note, f"Payment failed: {reason}" if reason else "Payment failed."
            )
            locked.save(update_fields=["payment_status", "admin_note"])
    order.refresh_from_db()
    return order


# ---------- Refunds ----------


REFUND_REQUESTED = "requested"  # made by payments.services.refund_order()
REFUND_REPORTED = "reported"  # reported by Razorpay's refund.processed webhook


def record_refund(order, refund_id, amount, *, source, by=None, reason="", refunded_in_total=None):
    """Count a Razorpay refund of `amount` rupees against the order, once. Returns the order.

    source: REFUND_REQUESTED when payments.services.refund_order() has just made the refund (by:
    the staff user), REFUND_REPORTED when the refund.processed webhook reports one (every refund,
    also those made in the Razorpay dashboard).

    Counting each refund once, whatever order the reports arrive in:
    - refunded_in_total (webhooks): the payment's amount_refunded at Razorpay when the event was
      sent, in rupees. refunded_amount becomes the larger of it and what is recorded, so a refund
      reported twice, late, or after a newer total adds nothing, and one made in the dashboard (or
      made by refund_order() whose save failed) is added.
    - otherwise: the refund's own amount is added unless its id is already recorded (the latest
      in razorpay_refund_id, every one in a dated admin_note line).
    A reported refund that adds nothing only gets a "processed" line in admin_note.

    Refunded in full (refunded_amount reaches the total): payment_status becomes "refunded"; a
    confirmed or processing order is cancelled (logged with the refund id) and its stock put back;
    a shipped or delivered order keeps its status and stock (the jars are with the customer). A
    partial refund leaves the payment "paid". The order row is locked first, like everywhere else.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if refunded_in_total is not None:
            added = max(refunded_in_total - locked.refunded_amount, ZERO)
        elif refund_id == locked.razorpay_refund_id or refund_id in locked.admin_note:
            added = ZERO
        else:
            added = amount
        if added <= 0:
            line = f"Refund {refund_id} processed by Razorpay."
            if source == REFUND_REPORTED and line not in locked.admin_note:
                locked.admin_note = _with_note(locked.admin_note, line)
                locked.save(update_fields=["admin_note"])
        else:
            locked.refunded_amount += added
            locked.razorpay_refund_id = refund_id
            if source == REFUND_REQUESTED:
                who = by.get_username() if getattr(by, "is_authenticated", False) else "the store"
                line = f"Refund {refund_id} of {rupee(amount)} requested by {who}"
                reason = " ".join(str(reason).split())
                line += f": {reason}." if reason else "."
            else:
                line = f"Refund {refund_id} of {rupee(amount)} reported by Razorpay."
            line += f" Refunded so far: {rupee(locked.refunded_amount)} of {rupee(locked.total)}."
            locked.admin_note = _with_note(locked.admin_note, line)
            fields = ["refunded_amount", "razorpay_refund_id", "admin_note"]
            event = f"Refund of {rupee(amount)} ({refund_id})"
            if source != REFUND_REQUESTED:
                event += " reported by Razorpay"
            _event(locked, by if source == REFUND_REQUESTED else None, event)
            in_full = locked.refunded_amount >= locked.total
            if in_full and locked.payment_status != PaymentStatus.REFUNDED:
                locked.payment_status = PaymentStatus.REFUNDED
                fields.append("payment_status")
            locked.save(update_fields=fields)
            cancels = in_full and locked.status in {OrderStatus.CONFIRMED, OrderStatus.PROCESSING}
            if in_full:
                if cancels:
                    # transition() tells the customer: cancelled, with the refund in the message.
                    transition(
                        locked, OrderStatus.CANCELLED, by=by, note=f"Refunded in full ({refund_id})"
                    )
                if locked.status not in {OrderStatus.SHIPPED, OrderStatus.DELIVERED}:
                    restock(locked)
            if not cancels:
                customer_updates.order_refunded(locked, added, refund_id)
    order.refresh_from_db()
    return order


def mark_cod_collected(order, by=None):
    """Record that the cash for a Cash on Delivery order was collected. Returns the order."""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if (
            locked.payment_method != PaymentMethod.COD
            or locked.payment_status != PaymentStatus.COD_PENDING
            or locked.status == OrderStatus.CANCELLED
        ):
            raise InvalidTransition(f"Order {locked.number} has no cash payment to collect.")
        who = by.get_username() if getattr(by, "is_authenticated", False) else "staff"
        locked.payment_status = PaymentStatus.COD_COLLECTED
        locked.paid_at = locked.paid_at or timezone.now()
        locked.admin_note = _with_note(locked.admin_note, f"Cash collected (marked by {who}).")
        locked.save(update_fields=["payment_status", "paid_at", "admin_note"])
        _event(locked, by, f"Cash collected ({rupee(locked.total)})")
    order.refresh_from_db()
    return order


def flag_for_attention(order, line):
    """Set needs_attention and add `line` to admin_note (dated), once: a line already in the note
    changes nothing (so a problem reported twice, or again after staff cleared the flag, isn't
    raised again). Returns the order. For problems a person must look at, e.g. a payment amount
    that doesn't match the order."""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if line not in locked.admin_note:
            _flag(locked, line)
    _copy(locked, order, ["needs_attention", "admin_note"])
    return order


# ---------- Staff notes and the "needs attention" flag ----------


def _who(by):
    return by.get_username() if getattr(by, "is_authenticated", False) else "staff"


def add_note(order, text, by=None):
    """Add a staff note to admin_note (the order's ledger) as "[25 Sep 2026 10:27, email] text".
    Returns the order. The row is locked and the ledger read again first, so lines that payments,
    refunds or webhooks wrote meanwhile are kept."""
    text = "\n".join(line.rstrip() for line in str(text).strip().splitlines())
    if not text:
        return order
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        locked.admin_note = _with_note(locked.admin_note, text, who=_who(by))
        locked.save(update_fields=["admin_note"])
    _copy(locked, order, ["admin_note"])
    return order


def flag_by_staff(order, by, reason):
    """Put the order on the "needs attention" list with the staff member's reason (in the ledger
    and the history). Returns the order."""
    reason = " ".join(str(reason).split())
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        locked.needs_attention = True
        locked.admin_note = _with_note(
            locked.admin_note, f"Flagged for attention: {reason}", who=_who(by)
        )
        locked.save(update_fields=["needs_attention", "admin_note"])
        _event(locked, by, f"Flagged for attention: {reason}")
    _copy(locked, order, ["needs_attention", "admin_note"])
    return order


def resolve_attention(order, by, note=""):
    """Take the order off the "needs attention" list, noting who did it (and what was done).
    Raises InvalidTransition when it isn't flagged. Returns the order."""
    note = " ".join(str(note).split())
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not locked.needs_attention:
            raise InvalidTransition(f"Order {locked.number} isn't flagged for attention.")
        line = "Marked as resolved" + (f": {note}" if note else "")
        locked.needs_attention = False
        locked.admin_note = _with_note(locked.admin_note, line, who=_who(by))
        locked.save(update_fields=["needs_attention", "admin_note"])
        _event(locked, by, line)
    _copy(locked, order, ["needs_attention", "admin_note"])
    return order


# ---------- Helpers ----------


def _with_note(existing, *lines, who=""):
    """admin_note with dated lines added at the end: "[25 Sep 2026 10:27] line", or
    "[25 Sep 2026 10:27, asha@example.com] line" for a person's note."""
    stamp = timezone.localtime().strftime("%d %b %Y %H:%M")
    if who:
        stamp = f"{stamp}, {who}"
    added = "\n".join(f"[{stamp}] {line}" for line in lines)
    return f"{existing.rstrip()}\n{added}" if existing.strip() else added


def _event(locked, by, note):
    """A history row for something that happened without a status change (cash collected, a
    refund, a flag): from_status and to_status are both the current status."""
    _log(locked, locked.status, locked.status, by, note)


def _flag(locked, line):
    locked.needs_attention = True
    locked.admin_note = _with_note(locked.admin_note, line)
    locked.save(update_fields=["needs_attention", "admin_note"])


def _order_with_payment(payment_id, locked):
    """The number of another order that already has this Razorpay payment id, or None."""
    if not payment_id:
        return None
    return (
        Order.objects.filter(razorpay_payment_id=payment_id)
        .exclude(pk=locked.pk)
        .values_list("number", flat=True)
        .first()
    )


def _copy(source, target, fields):
    if source is not target:
        for name in fields:
            setattr(target, name, getattr(source, name))
