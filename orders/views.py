"""Checkout, the pay page, the customer's order page, order tracking and the invoice.

Order pages are reached through a secret link (/orders/<number>/<token>/), so they are private:
never cached (never_cache sends Cache-Control: max-age=0, no-cache, no-store, must-revalidate,
private) and kept out of search engines (X-Robots-Tag here, <meta name="robots"> in the templates).
Decorators: https://docs.djangoproject.com/en/5.2/topics/http/decorators/
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps

from django.contrib import messages
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts.services import remember_address
from cart.services import billable_lines, cart_issues, cart_lines, get_cart
from catalog.templatetags.money import rupee
from core.templatetags.flash import has_message_tag
from core.templatetags.form_errors import error_links
from core.utils import over_limit
from payments import services as payments

from . import services
from .forms import NEW_ADDRESS, CheckoutForm, TrackOrderForm
from .models import Order, OrderStatus, PaymentMethod

logger = logging.getLogger(__name__)

CLOSED_MESSAGE = (
    "We're not taking new orders right now. Your cart is saved, so please check back soon."
)
NOT_FOUND_MESSAGE = "We couldn't find an order with those details."
TOO_MANY_MESSAGE = "Too many attempts, please try again in a few minutes."
# Order lookups allowed per visitor (core.utils.client_ip) in a window, so order numbers and
# phone numbers can't be tried by the thousand.
TRACK_LIMIT = 10
TRACK_WINDOW = 15 * 60
# A second click on "Place order" finds the cart already empty; within this window it is sent to
# the order the first click placed instead of an empty cart.
JUST_PLACED_WINDOW = timedelta(minutes=2)
# Seconds (connect, read) the pay page waits for Razorpay when it checks an earlier attempt.
RECONCILE_TIMEOUT = (3.05, 5)
# The address fields a saved address fills in (the name and mobile number are in step 1).
ADDRESS_FIELDS = ("line1", "line2", "city", "state", "pincode")
TIMELINE = (
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
)


def private_page(view):
    """never_cache plus X-Robots-Tag: noindex for pages behind an order's secret link."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    return never_cache(wrapped)


def _order_or_404(number, token):
    return get_object_or_404(Order, number=number, access_token=token)


# ---------- Checkout ----------


@dataclass(frozen=True)
class PaymentOption:
    """One payment method card on the checkout page."""

    method: str
    radio: object  # the BoundWidget for this choice (radio.tag, radio.id_for_label)
    totals: object  # cart.services.Totals when paying this way

    @property
    def is_online(self):
        return self.method == PaymentMethod.RAZORPAY

    @property
    def title(self):
        return "Pay online" if self.is_online else "Cash on Delivery"

    @property
    def description(self):
        if self.is_online:
            return "UPI, cards, net banking via Razorpay"
        return "Pay in cash when your order arrives"

    @property
    def extra(self):
        if self.method == PaymentMethod.COD and self.totals.cod_charge:
            return f"+{rupee(self.totals.cod_charge)} COD charge"
        return ""

    @property
    def button_label(self):
        return button_label(self.method, self.totals)


def _checkout_image(request):
    """Absolute URL of the square picture Razorpay Checkout shows: the store logo when one is
    uploaded, else the brand mark (static/img/brand-mark-256.png)."""
    logo = request.site_config.logo
    return request.build_absolute_uri(logo.url if logo else static("img/brand-mark-256.png"))


def button_label(method, totals):
    if method == PaymentMethod.RAZORPAY:
        return f"Continue to payment · {rupee(totals.total)}"
    if method == PaymentMethod.COD:
        return f"Place order · {rupee(totals.total)}"
    return "Place order"


def _address_book(user):
    """A signed-in customer's saved addresses, default first (Address.Meta.ordering); None for a
    guest. Only ever this customer's own rows: checkout never looks at anyone else's."""
    if not user.is_authenticated:
        return None
    return list(user.addresses.all())


def _initial(user, addresses):
    """What checkout starts with for a signed-in customer: their account's name, email and
    mobile number, then their default address (its recipient's name and number included),
    chosen in the address list."""
    if not user.is_authenticated:
        return {}
    initial = {"full_name": user.get_full_name(), "email": user.email, "phone": user.phone}
    if addresses:
        default = addresses[0]
        initial.update(default.checkout_data())
        initial["address_id"] = str(default.pk)
    return initial


def _checkout_form(request, config, quote, addresses, data=None):
    if data is None:
        initial = _initial(request.user, addresses)
        return CheckoutForm(config=config, free=quote.is_free, addresses=addresses, initial=initial)
    return CheckoutForm(data, config=config, free=quote.is_free, addresses=addresses)


def _remember_address(request, form):
    """Keep a typed-in address in the customer's address book when they ticked "Save this address
    to my account". The order is placed already, so a failure here is logged, never shown."""
    if not request.user.is_authenticated or not form.remember_address:
        return
    try:
        remember_address(request.user, form.cleaned_data)
    except DatabaseError:
        logger.exception("Could not save the checkout address for user %s.", request.user.pk)


def _just_placed(cart):
    """The order this cart became a moment ago (Cash on Delivery or ₹0), if any."""
    if cart is None:
        return None
    return (
        Order.objects.filter(
            source_cart_id=cart.pk, created_at__gte=timezone.now() - JUST_PLACED_WINDOW
        )
        .exclude(payment_method=PaymentMethod.RAZORPAY)
        .order_by("-pk")
        .first()
    )


def _empty_cart_redirect(request, cart):
    order = _just_placed(cart) if request.method == "POST" else None
    if order is not None:
        messages.info(request, f"Your order {order.number} has been placed.")
        return redirect(order)
    messages.info(request, "Your cart is empty. Add a pickle or two before checking out.")
    return redirect("cart:detail")


def _changed_message(quote, method):
    totals = quote.totals.get(method) or next(iter(quote.totals.values()))
    now = f"Your total is now {rupee(totals.total)}."
    if totals.coupon_error:
        return f"{totals.coupon_error} {now} Please check your order and place it again."
    return (
        f"Your cart or our prices changed since you opened checkout. {now} "
        "Please check your order and place it again."
    )


def _posted_method(request, quote):
    """The payment method a checkout POST chose ("none" when nothing is due)."""
    if quote.is_free:
        return PaymentMethod.NONE
    return request.POST.get("payment_method", "")


def _saved_address_options(form, addresses):
    """(radio, Address or None) for each choice of the address list; None is "a new address"."""
    if not addresses or "address_id" not in form.fields:
        return []
    by_id = {str(address.pk): address for address in addresses}
    return [(radio, by_id.get(radio.data["value"])) for radio in form["address_id"]]


def _render_checkout(request, cart, items, quote, form):
    if quote.is_free:
        selected, options = PaymentMethod.NONE, []
    else:
        options = [
            PaymentOption(radio.data["value"], radio, quote.totals[radio.data["value"]])
            for radio in form["payment_method"]
        ]
        value = form["payment_method"].value()
        selected = value if value in quote.totals else quote.methods[0]
    totals = quote.totals[selected]
    item_count = sum(item.quantity for item in items)
    addresses = form.addresses or []
    address_options = _saved_address_options(form, addresses)
    saved = {str(address.pk): address.checkout_data() for address in addresses}
    chosen = str(form["address_id"].value() or "") if address_options else ""
    address_errors = any(form[name].errors for name in ADDRESS_FIELDS)
    context = {
        "form": form,
        "error_links": error_links(form),
        # Signed-in customers: their saved addresses as radio cards. static/js/orders.js fills
        # the fields from the chosen one (saved_addresses) and folds the address fields away
        # while a saved address is chosen (collapse_address_fields: only with JavaScript, and
        # never while those fields show an error).
        "address_options": address_options,
        "saved_addresses": saved,
        "collapse_address_fields": chosen in saved and not address_errors,
        "new_address_value": NEW_ADDRESS,
        "cart": cart,
        "items": items,
        "item_count": item_count,
        "cart_item_count": item_count,  # saves the header its own count query
        "quote": quote,
        "options": options,
        "selected_method": selected,
        "selected_totals": totals,
        "button_label": button_label(selected, totals),
        "store_open": request.site_config.is_store_open,
        "closed_message": CLOSED_MESSAGE,
    }
    return render(request, "orders/checkout.html", context)


@require_http_methods(["GET", "HEAD", "POST"])
@private_page
def checkout(request):
    """One page: contact, address and payment. POST places the order.

    Refused (back to the cart with a message) while the cart is empty or has a line that can't be
    bought as it is; while the store is closed the page shows the form switched off and a POST is
    refused. Totals are cart.services.compute_totals() over billable_lines() for each payment
    method on offer, and the order is only placed for the totals the page showed for the method
    chosen (its checkout_key_<method>).
    """
    cart = get_cart(request)
    items = cart_lines(cart)
    if not items:
        return _empty_cart_redirect(request, cart)
    if cart_issues(cart, items):
        messages.error(
            request, "Some items in your cart need your attention before you can check out."
        )
        return redirect("cart:detail")
    config = request.site_config
    if request.method == "POST" and not config.is_store_open:
        messages.error(request, CLOSED_MESSAGE)
        return redirect("cart:detail")
    quote = services.quote_checkout(billable_lines(items), cart.coupon, config)
    addresses = _address_book(request.user)
    if request.method != "POST":
        form = _checkout_form(request, config, quote, addresses)
        return _render_checkout(request, cart, items, quote, form)

    form = _checkout_form(request, config, quote, addresses, request.POST)
    method = _posted_method(request, quote)
    posted_key = request.POST.get(f"checkout_key_{method}", "")
    if not form.is_valid():
        if method in quote.keys and posted_key != quote.keys[method]:
            form.add_error(None, _changed_message(quote, method))
        return _render_checkout(request, cart, items, quote, form)
    try:
        order = services.create_order_from_cart(
            cart, form.cleaned_data, request.user, config=config, expected_key=posted_key
        )
    except services.OutOfStock as error:
        messages.error(request, str(error))
        return redirect("cart:detail")
    except services.CartEmpty:
        return _empty_cart_redirect(request, cart)
    except services.TotalsChanged:
        # Show the page again with today's totals and the customer's details kept.
        cart = get_cart(request)
        items = cart_lines(cart)
        if not items or cart_issues(cart, items):
            return redirect("orders:checkout")
        quote = services.quote_checkout(billable_lines(items), cart.coupon, config)
        form = _checkout_form(request, config, quote, addresses, request.POST)
        form.is_valid()
        form.add_error(None, _changed_message(quote, _posted_method(request, quote)))
        return _render_checkout(request, cart, items, quote, form)
    except services.CheckoutError as error:
        form.add_error(None, str(error))
        return _render_checkout(request, cart, items, quote, form)
    _remember_address(request, form)
    if order.payment_method == PaymentMethod.RAZORPAY:
        return redirect(order.get_pay_url())
    return redirect(f"{order.get_absolute_url()}?placed=1")


@require_safe
@private_page
def pay(request, number, token):
    """Where an online order is paid, with Razorpay Standard Checkout (payments app).

    Orders not waiting for an online payment go to their order page. On a return visit Razorpay is
    asked first whether the earlier attempt was paid after all (payments.reconcile_order); if so
    the customer goes to the confirmed order. The page gets (or creates, once) the order's Razorpay
    order and hands Checkout.js its options through json_script. Checkout opens by itself once,
    unless the page shows an error message (for example after a failed attempt), and again from
    the Pay button. When Razorpay can't be reached (or the keys are not set) the page says so,
    with a "Try again" link, and answers 503.

    Cross-Origin-Opener-Policy is relaxed to same-origin-allow-popups on this page only: Checkout
    opens the bank's card or net banking authentication in a popup and must keep a reference to
    it, which Django's default same-origin policy cuts (window.open() then returns null and the
    payment fails with "Payment could not be completed"). The middleware only sets the header
    when a view hasn't (response.setdefault in django/middleware/security.py, 5.2.17).
    https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cross-Origin-Opener-Policy
    https://docs.djangoproject.com/en/5.2/ref/middleware/#cross-origin-opener-policy
    """
    order = _order_or_404(number, token)
    if not order.can_retry_payment and not order.is_payment_held:
        return redirect(order)
    if order.razorpay_order_id:
        # A second visit: the payment may have gone through without reaching us (tab closed during
        # Checkout's countdown, webhook late). A quick check with Razorpay; no answer, no harm.
        try:
            if payments.reconcile_order(order, timeout=RECONCILE_TIMEOUT):
                return redirect(f"{order.get_absolute_url()}?placed=1")
        except payments.PaymentGatewayError as error:
            logger.warning("Couldn't check %s with Razorpay: %s", order, error)
    items = list(
        order.items.select_related("variant__product").prefetch_related("variant__product__images")
    )
    context = {
        "order": order,
        "items": items,
        "gateway_error": False,
        "whatsapp_link": request.site_config.whatsapp_link(
            f"Hi! I need help paying for my order {order.number}."
        ),
    }
    if order.is_payment_held:
        # A payment is being confirmed: no Checkout, no Pay button.
        return render(request, "orders/pay.html", context)
    try:
        razorpay_order_id = payments.ensure_razorpay_order(order)
    except payments.PaymentGatewayError as error:
        logger.warning("Pay page for %s can't start a payment: %s", order, error)
        context["gateway_error"] = True
        return render(request, "orders/pay.html", context, status=503)
    context["checkout_options"] = payments.checkout_options(
        order, razorpay_order_id, request.site_config, image_url=_checkout_image(request)
    )
    shown = list(messages.get_messages(request))
    unverified = any(has_message_tag(message, payments.UNVERIFIED_TAG) for message in shown)
    context["auto_open"] = not unverified and all(m.level < messages.ERROR for m in shown)
    context["secondary_pay_button"] = unverified
    response = render(request, "orders/pay.html", context)
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
    return response


# ---------- The customer's order page ----------


@dataclass(frozen=True)
class TimelineStep:
    status: str
    label: str
    state: str  # "done", "current" or "upcoming"
    reached_at: datetime | None


def order_timeline(order, logs):
    """Confirmed -> Processing -> Shipped -> Delivered for a confirmed order ([] otherwise).

    Steps up to the order's status are done (the last of them current), with the time each was
    reached from the status log. A skipped step (confirmed straight to shipped) shows as done
    without a date.
    """
    if order.status not in TIMELINE:
        return []
    reached = {}
    for log in logs:
        if not log.is_event:  # cash collected, refunds, flags: no step reached
            reached.setdefault(log.to_status, log.created_at)
    reached.setdefault(OrderStatus.SHIPPED, order.shipped_at)
    reached.setdefault(OrderStatus.DELIVERED, order.delivered_at)
    position = TIMELINE.index(order.status)
    steps = []
    for index, status in enumerate(TIMELINE):
        if index < position:
            state = "done"
        elif index == position:
            state = "current"
        else:
            state = "upcoming"
        when = reached.get(status) if index <= position else None
        steps.append(TimelineStep(status, OrderStatus(status).label, state, when))
    return steps


def _banner(request, order):
    """Which banner a "?placed=1" link shows: "placed" for a confirmed (or already processing)
    order, "pay" for one still waiting for its payment, "" otherwise (e.g. cancelled)."""
    if request.GET.get("placed") != "1":
        return ""
    if order.status in {OrderStatus.CONFIRMED, OrderStatus.PROCESSING}:
        return "placed"
    if order.can_retry_payment:
        return "pay"
    return ""


def order_page_context(request, order):
    """What orders/detail.html needs for one order: its lines, status timeline and help links.
    Shared by the secret-link page below and the customer's account (accounts.views)."""
    items = list(
        order.items.select_related("variant__product").prefetch_related("variant__product__images")
    )
    logs = list(order.status_logs.all())
    cancelled_at = next(
        (
            log.created_at
            for log in logs
            if log.to_status == OrderStatus.CANCELLED and not log.is_event
        ),
        None,
    )
    return {
        "order": order,
        "items": items,
        "timeline": order_timeline(order, logs),
        "cancelled_at": cancelled_at,
        "banner": _banner(request, order),
        "whatsapp_link": request.site_config.whatsapp_link(
            f"Hi! I have a question about my order {order.number}."
        ),
    }


@require_safe
@private_page
def detail(request, number, token):
    order = _order_or_404(number, token)
    return render(request, "orders/detail.html", order_page_context(request, order))


@require_safe
@private_page
def invoice(request, number, token):
    """The printable invoice of a confirmed order; none while it waits for payment or once it is
    cancelled (Order.has_invoice)."""
    order = _order_or_404(number, token)
    if not order.has_invoice:
        raise Http404("This order has no invoice.")
    return render(request, "orders/invoice.html", {"order": order, "items": order.items.all()})


# ---------- Tracking ----------


@require_http_methods(["GET", "HEAD", "POST"])
@private_page
def track(request):
    """Find an order by its number and the mobile number used for it.

    Any mismatch gets the same message, so the page never tells whether an order number exists,
    and each visitor gets TRACK_LIMIT lookups per TRACK_WINDOW seconds (then a 429).
    """
    form = TrackOrderForm(request.POST if request.method == "POST" else None)
    not_found = too_many = False
    if form.is_bound:
        if over_limit("track", request, TRACK_LIMIT, TRACK_WINDOW):
            too_many = True
        elif form.is_valid():
            order = Order.objects.filter(
                number=form.cleaned_data["number"], phone=form.cleaned_data["phone"]
            ).first()
            if order is not None:
                return redirect(order)
            not_found = True
    context = {
        "form": form,
        "not_found": not_found,
        "not_found_message": NOT_FOUND_MESSAGE,
        "too_many": too_many,
        "too_many_message": TOO_MANY_MESSAGE,
    }
    return render(request, "orders/track.html", context, status=429 if too_many else 200)
