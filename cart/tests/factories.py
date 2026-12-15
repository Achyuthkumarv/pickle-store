"""Small helpers that build carts and coupons for the tests."""

from dataclasses import dataclass
from decimal import Decimal

from cart.models import Cart, CartItem, Coupon


def make_coupon(code="SAVE10", discount_type="percent", value="10.00", **fields):
    for name in ("min_order_amount", "max_discount"):
        if fields.get(name) is not None:
            fields[name] = Decimal(fields[name])
    return Coupon.objects.create(
        code=code, discount_type=discount_type, value=Decimal(value), **fields
    )


def make_cart(user=None, lines=(), coupon=None):
    """A cart with (variant, quantity) lines."""
    cart = Cart.objects.create(user=user, coupon=coupon)
    for variant, quantity in lines:
        CartItem.objects.create(cart=cart, variant=variant, quantity=quantity)
    return cart


@dataclass
class Line:
    """Stands in for a CartItem in compute_totals() tests (it only reads .line_total)."""

    line_total: Decimal


def lines(*amounts):
    return [Line(Decimal(amount)) for amount in amounts]


def add(client, variant, quantity=1, follow=False, **fields):
    """POST the product page / card form to cart:add (extra form fields: next, buy_now)."""
    data = {"variant_id": variant.pk, "quantity": quantity, **fields}
    return client.post("/cart/add/", data, follow=follow)
