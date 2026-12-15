"""Telling the customer (and the store) what happened to an order.

orders.services calls these inside the transaction that changes the order. Email always goes (to
every customer); a WhatsApp update also goes to customers who asked for one at checkout, when the
store has WhatsApp switched on (notifications.services). Both are sent after the commit, so a
change that is rolled back tells nobody anything.
"""

from functools import partial

from django.db import transaction

from notifications.models import WhatsAppMessage
from notifications.services import queue_order_update

from .emails import (
    send_new_order_alert,
    send_order_cancelled,
    send_order_confirmation,
    send_order_refunded,
    send_order_shipped,
)

Kind = WhatsAppMessage.Kind


def order_confirmed(order):
    transaction.on_commit(partial(send_order_confirmation, order.pk))
    transaction.on_commit(partial(send_new_order_alert, order.pk))
    queue_order_update(order, Kind.CONFIRMED)


def order_shipped(order):
    transaction.on_commit(partial(send_order_shipped, order.pk))
    queue_order_update(order, Kind.SHIPPED)


def order_cancelled(order):
    """A confirmed order was cancelled (by the store, or by a full refund)."""
    transaction.on_commit(partial(send_order_cancelled, order.pk))
    queue_order_update(order, Kind.CANCELLED)


def order_refunded(order, amount, refund_id):
    """A refund of `amount` rupees that didn't cancel the order (partial, or the order was
    already shipped), or one made before the payment was recorded here."""
    transaction.on_commit(partial(send_order_refunded, order.pk, amount))
    queue_order_update(order, Kind.REFUNDED, key=f"refunded:{refund_id}", amount=amount)
