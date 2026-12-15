"""Helpers that build orders for the tests."""

from decimal import Decimal

from cart.tests.factories import make_cart
from core.models import SiteConfig
from orders.models import Order, OrderItem, OrderStatus, PaymentMethod, PaymentStatus
from orders.services import create_order_from_cart

CHECKOUT_DATA = {
    "full_name": "Asha Rao",
    "email": "asha@example.com",
    "phone": "9876543210",
    "line1": "Flat 4B, Lotus Apartments",
    "line2": "Road No. 12, Banjara Hills",
    "city": "Hyderabad",
    "state": "TS",
    "pincode": "500034",
    "customer_note": "",
}


def checkout_data(**overrides):
    return {**CHECKOUT_DATA, **overrides}


def place_order(cart, payment_method="cod", user=None, config=None, **overrides):
    """create_order_from_cart() the way checkout calls it (cleaned form data)."""
    data = checkout_data(payment_method=payment_method, **overrides)
    return create_order_from_cart(cart, data, user, config=config or SiteConfig.get())


def order_for(lines, payment_method="cod", **overrides):
    """A cart with (variant, quantity) lines, turned into an order through the service."""
    return place_order(make_cart(lines=lines), payment_method=payment_method, **overrides)


def make_order(lines=(), status=OrderStatus.CONFIRMED, payment_method=PaymentMethod.COD, **fields):
    """An order written straight to the database (no checkout, no log, no stock change)."""
    payment_status = fields.pop(
        "payment_status",
        PaymentStatus.COD_PENDING if payment_method == PaymentMethod.COD else PaymentStatus.PENDING,
    )
    subtotal = sum((variant.price * quantity for variant, quantity in lines), Decimal("0.00"))
    values = {
        "full_name": "Asha Rao",
        "email": "asha@example.com",
        "phone": "9876543210",
        "line1": "Flat 4B, Lotus Apartments",
        "city": "Hyderabad",
        "state": "TS",
        "pincode": "500034",
        "subtotal": subtotal,
        "total": subtotal,
        "payment_method": payment_method,
        "payment_status": payment_status,
        "status": status,
        **fields,
    }
    order = Order.objects.create(**values)
    order.number = f"PKL-{order.pk:05d}"
    order.save(update_fields=["number"])
    for variant, quantity in lines:
        OrderItem.objects.create(
            order=order,
            variant=variant,
            product_name=variant.product.name,
            size_label=variant.size_label,
            unit_price=variant.price,
            quantity=quantity,
            line_total=variant.price * quantity,
        )
    return order
