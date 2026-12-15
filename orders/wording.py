"""Sentences about an order that the emails and the WhatsApp updates share, so both channels
always say the same thing."""

from catalog.templatetags.money import rupee

from .models import PaymentMethod, PaymentStatus


def payment_line(order):
    """How the order is paid, for the confirmation."""
    if order.payment_method == PaymentMethod.COD:
        return f"Cash on Delivery: please keep {rupee(order.total)} ready"
    if order.payment_method == PaymentMethod.NONE:
        return "Nothing to pay"
    return "Paid online"


def cancellation_note(order):
    """What happens to the customer's money now that the order is cancelled."""
    if order.refunded_amount > 0:
        return (
            f"Your refund of {rupee(order.refunded_amount)} is on its way to the account you paid "
            "from; banks usually take 5 to 7 working days."
        )
    if order.payment_status == PaymentStatus.COD_COLLECTED:
        return f"We will contact you about returning the {rupee(order.total)} you paid."
    if order.payment_method == PaymentMethod.NONE:
        return "Nothing was charged."
    return "No payment was taken."


def refund_note(amount):
    return (
        f"We have refunded {rupee(amount)} to the account you paid from; banks usually take 5 to 7 "
        "working days."
    )
