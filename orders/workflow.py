"""What staff can do with an order from the admin, and what each step does in plain words.

The order page's buttons and the order list's bulk actions (orders/admin.py) share these rules.
Every change goes through the services, never by writing a field here: orders.services
transition(), mark_cod_collected(), restock(), expire_unpaid_order(), and payments.services
reconcile_order() and refund_order(). Each function raises InvalidTransition or PaymentError
(str(error) is a sentence for staff) when the step can't be taken, and returns a sentence saying
what was done.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from catalog.templatetags.money import rupee
from payments.client import from_paise
from payments.services import RefundError, reconcile_order, refund_order

from . import services
from .models import Order, OrderStatus, PaymentMethod, PaymentStatus
from .services import InvalidTransition

# Statuses of an order that is on its way to the customer or with them: it can't be cancelled,
# and a full refund leaves its status and stock alone (orders.services.record_refund).
SENT = (OrderStatus.SHIPPED, OrderStatus.DELIVERED)
# Confirmed but not sent yet: to pack and ship. A full refund cancels these (jars back in stock).
NOT_SENT = (OrderStatus.CONFIRMED, OrderStatus.PROCESSING)
# An online order still unpaid this long after it was placed is listed as overdue.
UNPAID_AFTER = timedelta(hours=1)
# Courier names offered while typing (any other name can be typed).
COURIERS = (
    "India Post",
    "DTDC",
    "Delhivery",
    "Blue Dart",
    "Professional Couriers",
    "Shree Maruti Courier",
    "Ekart",
    "XpressBees",
)


class NotReadyToShip(InvalidTransition):
    """The courier or tracking number the shipped email needs is missing."""


# ---------- Work lists (the dashboard tiles and the order list's "to do" filter) ----------


def to_fulfil():
    """Confirmed or processing: to pack and ship."""
    return Q(status__in=NOT_SENT)


def unpaid_overdue(now=None):
    """Online orders still waiting for their payment an hour after they were placed."""
    now = now or timezone.now()
    return Q(status=OrderStatus.PENDING_PAYMENT, created_at__lt=now - UNPAID_AFTER)


def cash_to_collect():
    """Cash on Delivery orders that have gone out and whose cash isn't recorded yet."""
    return Q(
        payment_method=PaymentMethod.COD,
        payment_status=PaymentStatus.COD_PENDING,
        status__in=SENT,
    )


# ---------- Shipping ----------


def missing_shipping_details(order):
    """ "" when the order has what the shipped email needs (the courier and the tracking
    number), else what is missing, in words."""
    missing = []
    if not order.tracking_courier.strip():
        missing.append("the courier")
    if not order.tracking_number.strip():
        missing.append("the tracking number")
    return " and ".join(missing)


def start_processing(order, by):
    services.transition(order, OrderStatus.PROCESSING, by=by, note="Packing started")
    return f"Order {order.number} is now being processed."


def ship(order, by):
    """Mark the order shipped (the customer is emailed the courier and tracking number)."""
    missing = missing_shipping_details(order)
    if missing:
        raise NotReadyToShip(
            f"Order {order.number} can't be marked as shipped yet: save {missing} on the order "
            "page first."
        )
    note = f"Shipped with {order.tracking_courier}, tracking number {order.tracking_number}"
    services.transition(order, OrderStatus.SHIPPED, by=by, note=note)
    return (
        f"Order {order.number} is marked as shipped. {order.full_name} is being emailed the "
        "tracking number."
    )


def deliver(order, by):
    services.transition(order, OrderStatus.DELIVERED, by=by)
    message = f"Order {order.number} is marked as delivered."
    if order.payment_status == PaymentStatus.COD_PENDING:
        message += (
            f" Remember to mark the cash ({rupee(order.total)}) as collected once you have it."
        )
    return message


def collect_cash(order, by):
    services.mark_cod_collected(order, by=by)
    return f"Cash of {rupee(order.total)} recorded as collected for order {order.number}."


def flag(order, by, reason):
    """Put the order on the dashboard's "Needs attention" list, with a reason."""
    reason = " ".join(str(reason or "").split())
    if not reason:
        raise InvalidTransition("Please say why the order needs attention.")
    services.flag_by_staff(order, by, reason[:200])
    return f"Order {order.number} is flagged for attention."


def resolve(order, by, note=""):
    """Take the order off the "Needs attention" list (InvalidTransition when it isn't on it)."""
    services.resolve_attention(order, by, str(note or "")[:200])
    return f"Order {order.number} is marked as resolved."


def check_payment(order):
    """Ask Razorpay whether an order waiting for its payment was paid after all."""
    if (
        order.payment_method != PaymentMethod.RAZORPAY
        or order.status != OrderStatus.PENDING_PAYMENT
    ):
        raise InvalidTransition(f"Order {order.number} isn't waiting for an online payment.")
    if not order.razorpay_order_id:
        return (
            f"The customer hasn't reached the payment page for order {order.number} yet, so "
            "there is nothing to check at Razorpay."
        )
    if reconcile_order(order):
        return f"Razorpay has the payment: order {order.number} is now paid and confirmed."
    return f"Razorpay has no completed payment for order {order.number} yet."


# ---------- Cancelling ----------


@dataclass(frozen=True)
class Plan:
    """What a step would do to one order: allowed or not, and the reason in words."""

    order: Order
    allowed: bool
    summary: str


def jars_in_stock_count(order):
    """How many jars cancelling would put back (what deduct_stock() took)."""
    if not order.stock_deducted:
        return 0
    return sum(item.deducted_quantity for item in order.items.all())


def cancel_plan(order):
    """Whether the order can be cancelled from the admin, and what cancelling it does."""
    if order.status == OrderStatus.CANCELLED:
        return Plan(order, False, "It is already cancelled.")
    if order.status in SENT:
        return Plan(order, False, "It has been shipped already, so it can't be cancelled.")
    if order.payment_method == PaymentMethod.RAZORPAY:
        if order.is_payment_held:
            return Plan(
                order,
                False,
                "A payment for it is still being confirmed by Razorpay. Check the Razorpay "
                "dashboard (or use “Check payment with Razorpay”) before cancelling.",
            )
        if order.status == OrderStatus.PENDING_PAYMENT:
            return Plan(
                order,
                True,
                "It hasn't been paid. Razorpay is asked first: if the customer paid after all, "
                "the order is confirmed instead of cancelled.",
            )
        return Plan(
            order,
            False,
            "It was paid online: refund it instead (a full refund cancels it and puts the jars "
            "back).",
        )
    jars = jars_in_stock_count(order)
    back = f"{jars} jar{'s' if jars != 1 else ''} go{'es' if jars == 1 else ''} back into stock."
    summary = back if jars else "No stock was taken for it, so stock doesn't change."
    if order.payment_status == PaymentStatus.COD_COLLECTED:
        summary += f" You recorded {rupee(order.total)} cash as collected: return it yourself."
    elif order.payment_method == PaymentMethod.COD:
        summary = f"Cash on Delivery, nothing was paid. {summary}"
    return Plan(order, True, summary)


def cancel(order, by, reason=""):
    """Cancel the order in the way its payment allows. Returns a sentence for staff.

    - Online and unpaid: Razorpay is asked first (reconcile_order()); an order paid after all is
      confirmed instead and InvalidTransition says so. Razorpay not answering raises
      PaymentGatewayError and nothing is cancelled. Then expire_unpaid_order() cancels it under the
      row lock (a payment arriving that moment wins).
    - Cash on Delivery or nothing to pay: transition() to cancelled and restock() in one
      transaction.
    - Paid online: InvalidTransition (refund it; a full refund cancels it).
    """
    plan = cancel_plan(order)
    if not plan.allowed:
        raise InvalidTransition(f"Order {order.number} can't be cancelled: {plan.summary}")
    reason = " ".join(str(reason).split())
    who = by.get_username() if getattr(by, "is_authenticated", False) else "staff"
    note = f"Cancelled by {who}" + (f": {reason}" if reason else "")
    if order.payment_method == PaymentMethod.RAZORPAY:
        if reconcile_order(order):
            raise InvalidTransition(
                f"Order {order.number} was paid after all, so it is now confirmed instead of "
                "cancelled."
            )
        if not services.expire_unpaid_order(order, note=note, by=by):
            raise InvalidTransition(
                f"Order {order.number} is no longer waiting for its payment (it may have just "
                "been paid). Reload it and check."
            )
        return f"Order {order.number} is cancelled."
    with transaction.atomic():
        services.transition(order, OrderStatus.CANCELLED, by=by, note=note)
        restocked = services.restock(order)
    if restocked:
        return f"Order {order.number} is cancelled and its jars are back in stock."
    return f"Order {order.number} is cancelled."


# ---------- Refunds ----------


# Razorpay refunds at least ₹1: "The amount must be atleast INR 1.00" (observed in test mode).
SMALLEST_REFUND = Decimal("1.00")


def refund_blocker(order):
    """ "" when the order has an online payment that can be refunded, else why not."""
    if order.payment_method != PaymentMethod.RAZORPAY or not order.razorpay_payment_id:
        return "It wasn't paid online, so there is nothing to refund through Razorpay."
    if order.payment_status == PaymentStatus.REFUNDED or order.refundable_amount <= 0:
        return "It has been refunded in full already."
    if order.payment_status != PaymentStatus.PAID:
        return "Its online payment isn't confirmed."
    if order.refundable_amount < SMALLEST_REFUND:
        return (
            f"Only {rupee(order.refundable_amount)} is left, and a balance under ₹1 can't be "
            "refunded online."
        )
    return ""


PARTIAL_REFUND = (
    "The payment stays “Paid”, the order keeps its status and stock doesn't change. The rest can "
    "be refunded later."
)


def refund_outcome(order, amount):
    """What refunding `amount` rupees does to the order, in words (for the confirmation page)."""
    if order.refunded_amount + amount < order.total:
        left = order.refundable_amount - amount
        return (
            "This is a partial refund: the payment stays “Paid” and the order keeps its status. "
            f"{rupee(left)} can still be refunded later."
        )
    if order.status in NOT_SENT:
        jars = jars_in_stock_count(order)
        stock = (
            f"{jars} jar{'s' if jars != 1 else ''} go{'es' if jars == 1 else ''} back into stock"
            if jars
            else "stock doesn't change (none was taken)"
        )
        return f"This refunds the order in full: it is cancelled and {stock}."
    if order.status in SENT:
        return (
            "This refunds the order in full: the payment becomes “Refunded”. The order stays "
            f"{order.get_status_display().lower()} and stock doesn't change (the jars are with "
            "the customer)."
        )
    return "This refunds the order in full: the payment becomes “Refunded”."


def refund(order, amount, by, reason, refunded_before):
    """Refund `amount` rupees (a Decimal) through Razorpay. Returns a sentence for staff.

    refunded_before: Order.refunded_amount as shown on the confirmation page. The order row is
    locked and checked against it before refund_order() runs, in the same transaction, so a
    double click or a second person refunding meanwhile can't pay out twice: the second attempt
    finds the amount changed and stops with RefundError. refund_order() raises RefundError or
    PaymentGatewayError (Razorpay's own words) and records nothing then.
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.refunded_amount != Decimal(refunded_before):
            raise RefundError(
                f"Order {locked.number} was refunded meanwhile ({rupee(locked.refunded_amount)} "
                "so far). Check the amounts and try again."
            )
        result = refund_order(locked, amount, by=by, reason=reason)
    return (
        f"Refunded {rupee(from_paise(result['amount']))} for order {order.number} through "
        f"Razorpay (refund {result['id']}). The bank returns it to the customer in a few "
        "working days."
    )
