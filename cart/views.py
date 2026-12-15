"""The cart page and the POST-only actions that change the cart.

PLAN.md: plain HTML forms, POST then redirect, no JavaScript needed. Every action re-checks the
size, the stock and the quantity on the server; the cart page itself never changes anything.
Decorators: https://docs.djangoproject.com/en/5.2/topics/http/decorators/
"""

from django.contrib import messages
from django.contrib.messages import constants
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from catalog.models import Variant
from core.utils import safe_redirect_url

from . import services
from .forms import AddToCartForm, CouponForm, QuantityForm
from .models import CartItem

# Message.extra_tags read by base.html (core/templatetags/flash.py):
# https://docs.djangoproject.com/en/5.2/ref/contrib/messages/#adding-extra-message-tags
VIEW_CART_TAG = "view-cart"  # adds a "View cart" link

# static/js/drawer.js sends this header on its add, update and remove requests: they then answer
# with the drawer's HTML (cart/_drawer.html) instead of a message and a redirect. Without
# JavaScript the forms post normally and nothing changes.
DRAWER_HEADER = "X-Cart-Drawer"
LEVELS = {"success": constants.SUCCESS, "warning": constants.WARNING, "error": constants.ERROR}


def wants_drawer(request):
    return request.headers.get(DRAWER_HEADER) == "1"


def shown_at(element_id):
    """Extra tag asking for the message to be shown inside that element (static/js/main.js)."""
    return f"at-{element_id}"


def checkout_url():
    """The checkout page, or None until the orders app (Phase 4) adds orders:checkout."""
    try:
        return reverse("orders:checkout")
    except NoReverseMatch:
        return None


def safe_next_url(request):
    """POST["next"] when it is a page on this site, else "" (never an open redirect)."""
    return safe_redirect_url(request, request.POST.get("next", ""))


def _product_url(variant):
    """Where to send someone back to when adding this size failed: its product page, or the shop."""
    if variant is not None and variant.product.is_active and variant.product.category.is_active:
        return variant.product.get_absolute_url()
    return reverse("catalog:shop")


def _added_message(variant, quantity):
    what = services.describe(variant)
    if quantity == 1:
        return f"Added {what} to your cart."
    return f"Added {quantity} × {what} to your cart."


def _cart_and_item(request, item_id):
    """The visitor's cart and one of its lines; 404 for lines of any other cart."""
    cart = services.get_cart(request)
    if cart is None:
        raise Http404("There is no cart.")
    item = get_object_or_404(
        CartItem.objects.select_related("variant__product__category"), pk=item_id, cart=cart
    )
    return cart, item


def cart_context(request):
    """What the cart page and the drawer show: lines (with their problems), totals and counts."""
    cart = services.get_cart(request)
    items = services.cart_lines(cart)
    issues = services.cart_issues(cart, items)
    for item in items:
        item.issue = issues.get(item.pk)
    # The summary counts only what can be bought now: problem lines are left out, or counted at
    # the quantity still in stock, until the customer sorts them out.
    billable = services.billable_lines(items)
    coupon = cart.coupon if cart else None
    totals = services.compute_totals(billable, coupon, None, request.site_config)
    item_count = sum(item.quantity for item in items)
    return {
        "cart": cart,
        "items": items,
        "item_count": item_count,
        "billable_count": sum(line.quantity for line in billable),
        "cart_item_count": item_count,  # saves the header its own count query
        "totals": totals,
        "has_issues": bool(issues),
        "checkout_url": checkout_url(),
    }


@require_safe
@never_cache
def detail(request):
    return render(request, "cart/detail.html", cart_context(request))


@require_safe
@never_cache
def drawer(request):
    """The cart drawer's contents, an HTML fragment for static/js/drawer.js."""
    return render(request, "cart/_drawer.html", cart_context(request))


def respond(request, level, text, target, extra_tags="", *, drawer=True):
    """A cart action's answer: the drawer with `text` at its top when drawer.js asked for it
    (status 400 for an error, so the script shows it without opening the drawer), else the
    message and a redirect to `target`. drawer=False always redirects ("Buy now" goes on to
    checkout)."""
    if drawer and wants_drawer(request):
        context = {**cart_context(request), "notice": {"level": level, "text": text}}
        response = render(
            request, "cart/_drawer.html", context, status=400 if level == "error" else 200
        )
        add_never_cache_headers(response)
        return response
    messages.add_message(request, LEVELS[level], text, extra_tags=extra_tags)
    return redirect(target)


@require_POST
def add(request):
    """Add a size from the product page (then show the cart) or a product card (then go back)."""
    form = AddToCartForm(request.POST)
    form.is_valid()  # cleaned_data keeps the fields that are valid
    data = form.cleaned_data
    next_url = safe_next_url(request)
    variant = None
    if "variant_id" in data:
        variant = (
            Variant.objects.select_related("product__category")
            .filter(pk=data["variant_id"])
            .first()
        )
    back_url = next_url or _product_url(variant)
    if variant is None:
        text = "Sorry, that size isn't available. Please choose another one."
        return respond(request, "error", text, back_url)
    # A product card sends "next" ending in #product-<pk>: its messages are shown on that card.
    on_card = shown_at(f"product-{variant.product_id}") if next_url else ""
    if "quantity" not in data:
        text = "Please choose a quantity of 1 or more."
        return respond(request, "error", text, back_url, on_card)
    try:
        services.check_can_add(variant)  # before get_cart, so a refusal creates no cart
        cart = services.get_cart(request, create=True)
        _item, note = services.add_to_cart(cart, variant, data["quantity"])
    except services.CartError as error:
        return respond(request, "error", str(error), back_url, on_card)

    if data.get("buy_now"):
        target, tags = checkout_url() or reverse("cart:detail"), ""
    elif next_url:
        target, tags = next_url, f"{VIEW_CART_TAG} {on_card}"
    else:
        target, tags = reverse("cart:detail"), ""
    drawer = not data.get("buy_now")
    if note:
        return respond(request, "warning", note, target, tags, drawer=drawer)
    text = _added_message(variant, data["quantity"])
    return respond(request, "success", text, target, tags, drawer=drawer)


@require_POST
def update(request, item_id):
    cart, item = _cart_and_item(request, item_id)
    form = QuantityForm(request.POST)
    if not form.is_valid():
        text = "Please choose a quantity of 0 or more."
        return respond(request, "error", text, reverse("cart:detail"))
    item, note = services.set_quantity(cart, item, form.cleaned_data["quantity"])
    if item is None:
        return respond(request, "success", note, reverse("cart:detail"))
    # Back to the same line, so a phone does not jump to the top after every tap; the message is
    # shown on that line too (a stock warning at the top of the page would be out of view).
    tags = shown_at(f"line-{item.pk}")
    target = f"{reverse('cart:detail')}#line-{item.pk}"
    if note:
        return respond(request, "warning", note, target, tags)
    updated = f"Updated {services.describe(item.variant)} to {item.quantity}."
    return respond(request, "success", updated, target, tags)


@require_POST
def remove(request, item_id):
    cart, item = _cart_and_item(request, item_id)
    services.remove_item(cart, item)
    text = f"Removed {services.describe(item.variant)} from your cart."
    return respond(request, "success", text, reverse("cart:detail"))


@require_POST
def apply_coupon(request):
    cart = services.get_cart(request)
    form = CouponForm(request.POST)
    if cart is None:
        messages.error(request, "Add something to your cart before applying a coupon.")
    elif not form.is_valid():
        messages.error(request, "Please enter a valid coupon code.")
    elif error := services.apply_coupon(cart, form.cleaned_data["code"]):
        messages.error(request, error)
    else:
        messages.success(request, f"Coupon {cart.coupon.code} applied.")
    return redirect("cart:detail")


@require_POST
def remove_coupon(request):
    cart = services.get_cart(request)
    if cart is not None and cart.coupon is not None:
        code = cart.coupon.code
        services.remove_coupon(cart)
        messages.success(request, f"Coupon {code} removed.")
    return redirect("cart:detail")
