"""Cart operations and the one totals calculator (PLAN.md "Shared totals rule").

compute_totals() is the only place that works out discounts, delivery and COD charges; the cart
page, checkout and order creation all call it. Views and templates never do arithmetic on money.

Used by checkout (orders app): get_cart(), cart_lines(), cart_issues(), line_issue(),
billable_lines(), compute_totals() with request.site_config (or SiteConfig.get() outside a
request), and remove_ordered_items() once an order is confirmed.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal

from django.db import transaction
from django.db.models import F, Sum, Value
from django.db.models.functions import Least
from django.utils import timezone

from catalog.models import Variant
from catalog.templatetags.money import rupee

from .models import HUNDRED, PAISE, ZERO, Cart, CartItem, Coupon, money, normalize_code

logger = logging.getLogger(__name__)

# Session key holding a guest's Cart.pk. Never the session key itself: login() cycles it.
# https://docs.djangoproject.com/en/5.2/topics/http/sessions/
SESSION_CART_ID = "cart_id"
COD = "cod"  # the payment method that carries SiteConfig.cod_charge
RUPEE = Decimal("1")


class CartError(Exception):
    """A cart change that can't be made. str(error) is a sentence to show the customer."""


# ---------- Finding the cart ----------


def _session_cart_id(session):
    cart_id = session.get(SESSION_CART_ID) if session is not None else None
    # Only ever an int written by this module; anything else is ignored rather than trusted.
    return cart_id if isinstance(cart_id, int) and not isinstance(cart_id, bool) else None


def get_cart(request, create=False):
    """The visitor's cart, or None when they have none and create is False.

    Customers have one cart (Cart.user). Guests are tracked by request.session["cart_id"] and only
    see carts without a user. Looking a cart up never creates one: only create=True (adding to the
    cart) does, so browsing leaves no empty carts or sessions behind.
    """
    carts = Cart.objects.select_related("coupon")
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        if create:
            return carts.get_or_create(user=user)[0]
        return carts.filter(user=user).first()
    cart_id = _session_cart_id(getattr(request, "session", None))
    cart = carts.filter(pk=cart_id, user__isnull=True).first() if cart_id else None
    if cart is None and create:
        cart = Cart.objects.create()
        request.session[SESSION_CART_ID] = cart.pk
    return cart


def cart_lines(cart):
    """The cart's lines, oldest first, with the size, product, category and photos loaded."""
    if cart is None:
        return []
    return list(
        cart.items.select_related("variant__product__category").prefetch_related(
            "variant__product__images"
        )
    )


def cart_item_count(request):
    """Jars in the visitor's cart: one aggregate query, none for a guest without a cart."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        lines = CartItem.objects.filter(cart__user=user)
    else:
        cart_id = _session_cart_id(getattr(request, "session", None))
        if cart_id is None:
            return 0
        lines = CartItem.objects.filter(cart_id=cart_id, cart__user__isnull=True)
    # default=0: https://docs.djangoproject.com/en/5.2/ref/models/querysets/#aggregate-default
    return lines.aggregate(count=Sum("quantity", default=0))["count"]


# ---------- What can be bought ----------


def purchasable_variants():
    """Sizes that can be bought: active, of an active product in an active category."""
    return Variant.objects.filter(
        is_active=True, product__is_active=True, product__category__is_active=True
    )


def is_purchasable(variant):
    """purchasable_variants() for a loaded size (select_related("product__category") first)."""
    product = variant.product
    return variant.is_active and product.is_active and product.category.is_active


def describe(variant):
    """ "Avakaya Mango Pickle (250 g)", the way messages name a size."""
    return f"{variant.product.name} ({variant.size_label})"


def check_can_add(variant):
    """Raise CartError unless the size can be added to a cart right now."""
    if not is_purchasable(variant):
        raise CartError(f"Sorry, {describe(variant)} is no longer available.")
    if variant.stock <= 0:
        raise CartError(f"Sorry, {describe(variant)} is sold out right now.")


# ---------- Changing the cart ----------


def _stock_note(variant, in_cart):
    return (
        f"We only have {variant.stock} of {describe(variant)} in stock, so your cart has {in_cart}."
    )


def add_to_cart(cart, variant, quantity):
    """Add `quantity` jars of `variant`. Returns (item, note); note explains a stock cap or is None.

    Raises CartError for sizes that can't be bought. The line never holds more than the stock:
    the increment runs in the database as F("quantity") + n capped by Least(), inside atomic().
    """
    check_can_add(variant)
    if quantity < 1:
        raise CartError("Please choose a quantity of 1 or more.")
    stock = variant.stock
    step = min(quantity, stock)  # keeps absurd requests out of the query
    with transaction.atomic():
        item, created = CartItem.objects.get_or_create(
            cart=cart, variant=variant, defaults={"quantity": step}
        )
        before = 0 if created else item.quantity
        if not created:
            # https://docs.djangoproject.com/en/5.2/ref/models/expressions/#f-expressions
            # https://docs.djangoproject.com/en/5.2/ref/models/database-functions/#least
            CartItem.objects.filter(pk=item.pk).update(
                quantity=Least(F("quantity") + step, Value(stock))
            )
            item.refresh_from_db(fields=["quantity"])
        cart.touch()
    item.variant = variant
    note = _stock_note(variant, item.quantity) if before + quantity > item.quantity else None
    return item, note


def set_quantity(cart, item, quantity):
    """Set a line's quantity. 0 removes the line; more than the stock is capped at the stock.

    Returns (item, note): item is None when the line was removed; note is a sentence for the
    customer or None. A size that can't be bought any more can only be removed.
    """
    variant = item.variant
    if quantity <= 0:
        remove_item(cart, item)
        return None, f"Removed {describe(variant)} from your cart."
    if not is_purchasable(variant) or variant.stock <= 0:
        return item, f"Sorry, {describe(variant)} can't be bought right now. Please remove it."
    new_quantity = min(quantity, variant.stock)
    if new_quantity != item.quantity:
        item.quantity = new_quantity
        item.save(update_fields=["quantity"])
        cart.touch()
    note = _stock_note(variant, new_quantity) if quantity > new_quantity else None
    return item, note


def remove_item(cart, item):
    item.delete()
    cart.touch()


# ---------- Coupons ----------


def coupon_error(coupon, subtotal, now=None):
    """Why the coupon can't be used on this subtotal (a sentence for customers), or None."""
    error = coupon.availability_error(now)
    if error:
        return error
    if subtotal < coupon.min_order_amount:
        missing = coupon.min_order_amount - subtotal
        return (
            f"Coupon {coupon.code} needs an order of {rupee(coupon.min_order_amount)} or more. "
            f"Add {rupee(missing)} more to use it."
        )
    return None


def apply_coupon(cart, code):
    """Put the coupon with this code on the cart. Returns an error sentence, or None when applied.

    Checks that it is active, within its dates, under its usage limit and that the cart reaches
    its minimum order, counting only what can be bought now (billable_lines). A failed attempt
    leaves any applied coupon in place.
    """
    code = normalize_code(code)
    if not code:
        return "Please enter a coupon code."
    coupon = Coupon.objects.filter(code=code).first()
    if coupon is None:
        return f"Sorry, {code[:30]} isn't a valid coupon code."
    items = list(cart.items.select_related("variant__product__category"))
    if not items:
        return "Add something to your cart before applying a coupon."
    error = coupon_error(coupon, subtotal_of(billable_lines(items)))
    if error:
        return error
    cart.coupon = coupon
    cart.save(update_fields=["coupon", "updated_at"])
    return None


def remove_coupon(cart):
    cart.coupon = None
    cart.save(update_fields=["coupon", "updated_at"])


# ---------- Totals (the single implementation) ----------


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount: Decimal
    shipping: Decimal
    cod_charge: Decimal
    total: Decimal
    coupon_code: str = ""  # the coupon on the cart, even when it doesn't apply
    coupon_error: str = ""  # why that coupon gives no discount right now
    free_shipping_threshold: Decimal = ZERO
    # Whole rupees to add for free delivery (amount_to_free_delivery() rounded up); 0 when
    # delivery is free already or no amount would make it free.
    free_shipping_remaining: Decimal = ZERO

    @property
    def amount_after_discount(self):
        return self.subtotal - self.discount

    @property
    def free_shipping_unlocked(self):
        return (
            self.subtotal > 0
            and self.free_shipping_threshold > 0
            and self.amount_after_discount >= self.free_shipping_threshold
        )

    @property
    def free_shipping_progress(self):
        """0-100: the amount payable (after the discount) as a share of the threshold."""
        if self.free_shipping_threshold <= 0:
            return 100
        ratio = self.amount_after_discount * 100 / self.free_shipping_threshold
        return max(0, min(100, int(ratio)))


def subtotal_of(items):
    return money(sum((item.line_total for item in items), ZERO))


def _round_up(amount, step):
    return amount.quantize(step, rounding=ROUND_CEILING)


def _discount(coupon, subtotal, now):
    """(discount, error): the coupon's discount on this subtotal, or 0 and why it doesn't apply."""
    if coupon is None:
        return ZERO, ""
    error = coupon_error(coupon, subtotal, now)
    if error:
        return ZERO, error
    return min(coupon.discount_for(subtotal), subtotal), ""


def config_amount(config, name):
    """A money setting from SiteConfig, never below zero. The admin and the database refuse
    negative values; this is the last guard, so a bad value can't lower any order total."""
    value = money(getattr(config, name))
    if value < 0:
        logger.error("SiteConfig.%s is negative (%s); using 0.", name, value)
        return ZERO
    return value


def _shipping(subtotal, discount, config):
    """Free when subtotal - discount reaches the threshold (or the cart is empty), else flat."""
    if subtotal <= 0 or subtotal - discount >= config_amount(config, "free_shipping_threshold"):
        return ZERO
    return config_amount(config, "flat_shipping_charge")


def amount_to_free_delivery(subtotal, coupon, config, now=None):
    """The least the subtotal must grow by for free delivery (in paise); None if it never will.

    It counts how the coupon changes as the subtotal grows: below its minimum order it gives
    nothing and from there on it applies (so crossing the minimum can lower the amount payable);
    a percentage grows with the subtotal up to max_discount; a fixed amount comes off in full.
    The few subtotals where free delivery can start are worked out directly, each is checked
    with the arithmetic compute_totals() uses, and the smallest one that qualifies wins.
    0 when delivery is free already.
    """
    now = now or timezone.now()

    def is_free(amount):
        return _shipping(amount, _discount(coupon, amount, now)[0], config) == ZERO

    if is_free(subtotal):
        return ZERO
    threshold = config_amount(config, "free_shipping_threshold")
    candidates = {max(subtotal, threshold)}  # with no discount in play
    if coupon is not None and coupon.is_valid_now(now):
        floor = max(subtotal, coupon.min_order_amount)  # the coupon applies from here on
        candidates.add(floor)
        if coupon.discount_type == Coupon.DiscountType.PERCENT:
            rate = coupon.value / HUNDRED
            if rate < 1:  # subtotal * (1 - rate) >= threshold
                candidates.add(max(floor, _round_up(threshold / (1 - rate), PAISE)))
            if coupon.max_discount is not None:  # subtotal - max_discount >= threshold
                candidates.add(max(floor, threshold + coupon.max_discount))
        else:  # subtotal - value >= threshold
            candidates.add(max(floor, threshold + coupon.value))
    qualifying = sorted(amount for amount in candidates if is_free(amount))
    if not qualifying:
        return None
    best = qualifying[0]
    # Discounts are rounded to paise, so a paisa or two less can still qualify.
    for _ in range(3):
        if best - PAISE < subtotal or not is_free(best - PAISE):
            break
        best -= PAISE
    return best - subtotal


def compute_totals(items, coupon, payment_method, config):
    """Subtotal, discount, delivery, COD charge and total for these lines.

    items: anything with .line_total; the cart page passes billable_lines(), so jars that can't
    be bought are not counted. coupon: the cart's Coupon or None; one that doesn't apply (dates,
    usage limit, minimum order) gives no discount and sets coupon_error. payment_method: "cod"
    adds SiteConfig.cod_charge; anything else (None on the cart page, or "razorpay") adds
    nothing. config: the SiteConfig row.

    The discount never exceeds the subtotal and is taken off before the free-delivery comparison:
    delivery is free when subtotal - discount >= free_shipping_threshold, else flat_shipping_charge.
    An empty cart owes nothing. Every amount is a Decimal rounded to paise.
    """
    now = timezone.now()
    subtotal = subtotal_of(items)
    discount, error = _discount(coupon, subtotal, now)
    shipping = _shipping(subtotal, discount, config)
    cod_charge = (
        config_amount(config, "cod_charge") if subtotal > 0 and payment_method == COD else ZERO
    )
    remaining = ZERO
    if shipping > 0:
        needed = amount_to_free_delivery(subtotal, coupon, config, now)
        if needed:
            remaining = money(_round_up(needed, RUPEE))
    return Totals(
        subtotal=subtotal,
        discount=discount,
        shipping=shipping,
        cod_charge=cod_charge,
        total=money(subtotal - discount + shipping + cod_charge),
        coupon_code=coupon.code if coupon is not None else "",
        coupon_error=error,
        free_shipping_threshold=config_amount(config, "free_shipping_threshold"),
        free_shipping_remaining=remaining,
    )


# ---------- Problems with lines ----------


@dataclass(frozen=True)
class CartIssue:
    """Why a line can't be checked out as it is.

    kind: "unavailable" (size, product or category switched off), "sold_out" (no stock) or
    "short" (more in the cart than in stock; `available` says how many are left).
    """

    kind: str
    available: int = 0

    @property
    def message(self):
        if self.kind == "unavailable":
            return "No longer available"
        if self.kind == "sold_out":
            return "Sold out"
        return f"Only {self.available} left"

    @property
    def fix(self):
        """What the customer should do: "remove it" or "update quantity"."""
        return "update quantity" if self.kind == "short" else "remove it"


def line_issue(item):
    variant = item.variant
    if not is_purchasable(variant):
        return CartIssue("unavailable")
    if variant.stock <= 0:
        return CartIssue("sold_out")
    if item.quantity > variant.stock:
        return CartIssue("short", available=variant.stock)
    return None


@dataclass(frozen=True)
class BillableLine:
    """A cart line as it could be sold right now (see billable_lines)."""

    item: CartItem
    quantity: int

    @property
    def line_total(self):
        return money(self.item.variant.price * self.quantity)


def billable_lines(items):
    """What the cart could be charged for now: lines without a problem in full, "short" lines at
    the quantity still in stock; unavailable and sold-out lines are left out. The cart page
    totals, the coupon minimum and the free-delivery hint all count these, never jars that can't
    be bought. Lines need select_related("variant__product__category").
    """
    lines = []
    for item in items:
        issue = line_issue(item)
        if issue is None:
            lines.append(BillableLine(item, item.quantity))
        elif issue.kind == "short":
            lines.append(BillableLine(item, issue.available))
    return lines


def cart_issues(cart, items=None):
    """{CartItem.pk: CartIssue} for the lines that can't be checked out as they are.

    Read-only: nothing is changed, so the cart page can point problems out on GET and checkout
    (Phase 4) can refuse to start until they are fixed. Pass `items` from cart_lines() to reuse
    loaded lines; otherwise they are loaded here.
    """
    if items is None:
        items = cart_lines(cart)
    return {item.pk: issue for item in items if (issue := line_issue(item)) is not None}


# ---------- After an order ----------


def remove_ordered_items(cart_id, order):
    """Take what `order` bought out of the cart it came from (Order.source_cart_id).

    Each ordered size's quantity is subtracted from the cart line (lines that reach 0 are
    deleted), so anything added in another tab meanwhile stays. The cart's coupon is cleared when
    it is the one the order used (order.coupon_code is only set when it gave a discount). Called
    when an order is confirmed: at once for Cash on Delivery and ₹0 orders, from mark_paid() for
    online ones (also when a webhook confirms the payment, with no browser session around). A cart
    that no longer exists is skipped.

    Locks: the cart lines, then the cart row; the same order as add_to_cart() and merge_carts().
    The same few queries whatever the number of lines: one DELETE for the lines that reach 0, one
    bulk_update() for the rest.
    https://docs.djangoproject.com/en/5.2/ref/models/querysets/#bulk-update
    """
    if not cart_id:
        return
    ordered = {}
    for variant_id, quantity in order.items.exclude(variant=None).values_list(
        "variant_id", "quantity"
    ):
        ordered[variant_id] = ordered.get(variant_id, 0) + quantity
    with transaction.atomic():
        lines = list(
            CartItem.objects.select_for_update()
            .filter(cart_id=cart_id, variant_id__in=ordered)
            .order_by("pk")
        )
        kept, emptied = [], []
        for item in lines:
            item.quantity -= ordered[item.variant_id]
            if item.quantity > 0:
                kept.append(item)
            else:
                emptied.append(item.pk)
        if emptied:
            CartItem.objects.filter(pk__in=emptied).delete()
        if kept:
            CartItem.objects.bulk_update(kept, ["quantity"])
        changes = {"updated_at": timezone.now()}
        if order.coupon_code:
            used = Cart.objects.filter(pk=cart_id, coupon__code=order.coupon_code)
            if used.exists():
                changes["coupon"] = None
        Cart.objects.filter(pk=cart_id).update(**changes)


# ---------- Login merge and clean-up ----------


def merge_carts(source, target):
    """Move source's lines into target, then delete source.

    Quantities of the same size are added up and capped at the stock; a size with no stock keeps
    its quantity so the cart page can point it out. The coupon moves across when target has none.
    """
    if source.pk == target.pk:
        return target
    with transaction.atomic():
        existing = {item.variant_id: item for item in target.items.select_related("variant")}
        for item in source.items.select_related("variant"):
            match = existing.get(item.variant_id)
            quantity = item.quantity + (match.quantity if match else 0)
            if item.variant.stock > 0:
                quantity = min(quantity, item.variant.stock)
            if match is None:
                item.cart = target
                item.quantity = quantity
                item.save(update_fields=["cart", "quantity"])
            else:
                match.quantity = quantity
                match.save(update_fields=["quantity"])
        if target.coupon_id is None and source.coupon_id is not None:
            target.coupon_id = source.coupon_id
        target.save(update_fields=["coupon", "updated_at"])
        # An online order placed from the guest cart and not paid yet clears the cart it came from
        # once it is paid (orders.services.mark_paid via source_cart_id): from now on that is the
        # customer's cart. Imported here because the orders app builds on this module.
        from orders.models import Order, OrderStatus

        Order.objects.filter(source_cart_id=source.pk, status=OrderStatus.PENDING_PAYMENT).update(
            source_cart_id=target.pk
        )
        source.delete()
    return target


def merge_guest_cart_on_login(session, user):
    """Hand the guest cart in this session to the customer who just logged in.

    Their own cart absorbs it (merge_carts), or it simply becomes theirs when they had none.
    Afterwards session["cart_id"] points at the customer's cart.
    """
    cart_id = _session_cart_id(session)
    guest = Cart.objects.filter(pk=cart_id, user__isnull=True).first() if cart_id else None
    own = Cart.objects.filter(user=user).first()
    if guest is not None:
        if own is None:
            guest.user = user
            guest.save(update_fields=["user", "updated_at"])
            own = guest
        else:
            merge_carts(guest, own)
    if own is not None:
        session[SESSION_CART_ID] = own.pk
    else:
        session.pop(SESSION_CART_ID, None)
    return own


def purge_stale_guest_carts(days=30):
    """Delete guest carts not changed for `days` days (0 means all). Returns how many went."""
    cutoff = timezone.now() - timedelta(days=days)
    _, deleted = Cart.objects.filter(user__isnull=True, updated_at__lt=cutoff).delete()
    return deleted.get(Cart._meta.label, 0)
