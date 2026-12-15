from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone

from cart import services
from cart.models import Cart, CartItem
from catalog.tests.factories import make_category, make_product

from .factories import make_cart, make_coupon

pytestmark = pytest.mark.django_db


@pytest.fixture
def customer():
    return get_user_model().objects.create_user("asha@example.com", "pw")


def guest_request(rf, cart_id=None):
    request = rf.get("/")
    request.user = AnonymousUser()
    request.session = SessionStore()
    if cart_id is not None:
        request.session["cart_id"] = cart_id
    return request


# ---------- get_cart ----------


def test_get_cart_never_creates_one_unless_asked(rf):
    request = guest_request(rf)

    assert services.get_cart(request) is None
    assert Cart.objects.count() == 0
    assert "cart_id" not in request.session


def test_guest_cart_is_created_on_demand_and_kept_in_the_session(rf):
    request = guest_request(rf)

    cart = services.get_cart(request, create=True)

    assert request.session["cart_id"] == cart.pk
    assert cart.user is None
    assert services.get_cart(request) == cart


def test_a_guest_can_not_reach_a_customers_cart_through_the_session(rf, customer):
    theirs = make_cart(user=customer)
    request = guest_request(rf, cart_id=theirs.pk)

    assert services.get_cart(request) is None


@pytest.mark.parametrize("stored", ["7", 7.0, True, None, [1]])
def test_odd_session_values_are_ignored(rf, stored):
    request = guest_request(rf)
    request.session["cart_id"] = stored

    assert services.get_cart(request) is None


def test_customers_get_their_own_cart(rf, customer):
    request = rf.get("/")
    request.user = customer
    request.session = SessionStore()

    assert services.get_cart(request) is None
    cart = services.get_cart(request, create=True)
    assert cart.user == customer
    assert services.get_cart(request, create=True) == cart
    assert Cart.objects.count() == 1


# ---------- add_to_cart ----------


def test_add_creates_a_line_then_increments_it(small):
    cart = make_cart()

    item, note = services.add_to_cart(cart, small, 2)
    again, again_note = services.add_to_cart(cart, small, 3)

    assert (note, again_note) == (None, None)
    assert again.pk == item.pk
    assert again.quantity == 5
    assert CartItem.objects.get().quantity == 5


def test_add_is_capped_at_the_stock(large):
    cart = make_cart()

    item, note = services.add_to_cart(cart, large, 5)

    assert item.quantity == 3
    assert note == "We only have 3 of Mango Pickle (1 kg) in stock, so your cart has 3."


def test_adding_more_than_is_left_keeps_the_line_at_the_stock(large):
    cart = make_cart(lines=[(large, 2)])

    item, note = services.add_to_cart(cart, large, 2)

    assert item.quantity == 3
    assert "so your cart has 3" in note


def test_absurd_quantities_are_capped_before_the_query(small):
    cart = make_cart()

    item, note = services.add_to_cart(cart, small, 10**30)

    assert item.quantity == 10
    assert note


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("variant", "Sorry, Mango Pickle (250 g) is no longer available."),
        ("product", "Sorry, Mango Pickle (250 g) is no longer available."),
        ("category", "Sorry, Mango Pickle (250 g) is no longer available."),
        ("stock", "Sorry, Mango Pickle (250 g) is sold out right now."),
    ],
)
def test_sizes_that_can_not_be_bought_are_refused(small, change, message):
    if change == "variant":
        small.is_active = False
    elif change == "product":
        small.product.is_active = False
    elif change == "category":
        small.product.category.is_active = False
    else:
        small.stock = 0
    cart = make_cart()

    with pytest.raises(services.CartError) as error:
        services.add_to_cart(cart, small, 1)

    assert str(error.value) == message
    assert not cart.items.exists()


def test_purchasable_variants_matches_is_purchasable(small, medium):
    hidden = make_product("Hidden", category=make_category("Seasonal", is_active=False))
    medium.is_active = False
    medium.save()

    ids = set(services.purchasable_variants().values_list("pk", flat=True))

    assert small.pk in ids
    assert medium.pk not in ids
    assert hidden.variants.get().pk not in ids


# ---------- set_quantity and remove ----------


def test_set_quantity(small):
    cart = make_cart(lines=[(small, 2)])
    item = cart.items.get()

    item, note = services.set_quantity(cart, item, 4)

    assert (item.quantity, note) == (4, None)
    assert CartItem.objects.get().quantity == 4


def test_set_quantity_is_capped_at_the_stock(small):
    cart = make_cart(lines=[(small, 2)])

    item, note = services.set_quantity(cart, cart.items.get(), 50)

    assert item.quantity == 10
    assert note == "We only have 10 of Mango Pickle (250 g) in stock, so your cart has 10."


def test_setting_zero_removes_the_line(small):
    cart = make_cart(lines=[(small, 2)])

    item, note = services.set_quantity(cart, cart.items.get(), 0)

    assert item is None
    assert note == "Removed Mango Pickle (250 g) from your cart."
    assert not CartItem.objects.exists()


def test_unavailable_lines_can_only_be_removed(small):
    cart = make_cart(lines=[(small, 2)])
    small.product.is_active = False
    small.product.save()

    item, note = services.set_quantity(cart, cart.items.select_related("variant").get(), 3)

    assert item.quantity == 2
    assert "Please remove it" in note
    assert CartItem.objects.get().quantity == 2


# ---------- coupons ----------


def test_apply_coupon(small, config):
    cart = make_cart(lines=[(small, 3)])
    coupon = make_coupon("WELCOME10", min_order_amount="499")

    assert services.apply_coupon(cart, "  welcome10 ") is None

    cart.refresh_from_db()
    assert cart.coupon == coupon


@pytest.mark.parametrize(
    ("coupon_fields", "error"),
    [
        ({"is_active": False}, "Coupon WELCOME10 is no longer active."),
        (
            {"valid_until": timezone.now() - timedelta(days=1)},
            "Coupon WELCOME10 has expired.",
        ),
        (
            {"valid_from": timezone.now() + timedelta(days=1)},
            "Coupon WELCOME10 isn't valid yet.",
        ),
        ({"usage_limit": 10, "used_count": 10}, "Coupon WELCOME10 has reached its usage limit."),
        (
            {"min_order_amount": "499"},
            "Coupon WELCOME10 needs an order of ₹499 or more. Add ₹101 more to use it.",
        ),
    ],
)
def test_apply_coupon_refusals(small, coupon_fields, error):
    cart = make_cart(lines=[(small, 2)])  # ₹398
    make_coupon("WELCOME10", **coupon_fields)

    assert services.apply_coupon(cart, "WELCOME10") == error

    cart.refresh_from_db()
    assert cart.coupon is None


def test_unknown_codes_and_empty_carts(small):
    make_coupon("WELCOME10")
    empty = make_cart()

    assert services.apply_coupon(make_cart(lines=[(small, 1)]), "NOPE") == (
        "Sorry, NOPE isn't a valid coupon code."
    )
    assert services.apply_coupon(empty, " ") == "Please enter a coupon code."
    assert services.apply_coupon(empty, "WELCOME10") == (
        "Add something to your cart before applying a coupon."
    )


def test_a_failed_attempt_keeps_the_applied_coupon(small):
    applied = make_coupon("FIRST")
    make_coupon("EXPIRED", valid_until=timezone.now() - timedelta(days=1))
    cart = make_cart(lines=[(small, 1)], coupon=applied)

    assert services.apply_coupon(cart, "EXPIRED") == "Coupon EXPIRED has expired."

    cart.refresh_from_db()
    assert cart.coupon == applied


def test_remove_coupon(small):
    cart = make_cart(lines=[(small, 1)], coupon=make_coupon())

    services.remove_coupon(cart)

    cart.refresh_from_db()
    assert cart.coupon is None


# ---------- cart_issues ----------


def test_cart_issues_point_out_problems_without_changing_anything(small, medium, large):
    cart = make_cart(lines=[(small, 2), (medium, 4), (large, 2)])
    small.is_active = False
    small.save()
    medium.stock = 3
    medium.save()
    large.stock = 0
    large.save()

    issues = services.cart_issues(cart)

    by_size = {item.variant.size_label: issues.get(item.pk) for item in services.cart_lines(cart)}
    assert by_size["250 g"] == services.CartIssue("unavailable")
    assert by_size["500 g"] == services.CartIssue("short", available=3)
    assert by_size["1 kg"] == services.CartIssue("sold_out")
    assert [issue.message for issue in by_size.values()] == [
        "No longer available",
        "Only 3 left",
        "Sold out",
    ]
    assert [issue.fix for issue in by_size.values()] == [
        "remove it",
        "update quantity",
        "remove it",
    ]
    assert sorted(cart.items.values_list("quantity", flat=True)) == [2, 2, 4]


def test_healthy_cart_has_no_issues(small):
    cart = make_cart(lines=[(small, 10)])

    assert services.cart_issues(cart) == {}
    assert services.cart_issues(None) == {}


# ---------- merge_carts ----------


def test_merge_adds_quantities_caps_them_and_moves_the_rest(customer, small, large):
    guest = make_cart(lines=[(small, 2), (large, 2)], coupon=make_coupon("GUEST"))
    own = make_cart(user=customer, lines=[(large, 2)])

    services.merge_carts(guest, own)

    assert not Cart.objects.filter(pk=guest.pk).exists()
    quantities = {item.variant.size_label: item.quantity for item in own.items.all()}
    assert quantities == {"250 g": 2, "1 kg": 3}  # 2 + 2 of the 1 kg, capped at 3 in stock
    own.refresh_from_db()
    assert own.coupon.code == "GUEST"


def test_merge_keeps_the_customers_own_coupon(customer, small):
    guest = make_cart(lines=[(small, 1)], coupon=make_coupon("GUEST"))
    own = make_cart(user=customer, coupon=make_coupon("MINE"))

    services.merge_carts(guest, own)

    own.refresh_from_db()
    assert own.coupon.code == "MINE"


def test_merge_keeps_sold_out_lines_for_the_cart_page_to_flag(customer, small):
    small.stock = 0
    small.save()
    guest = make_cart(lines=[(small, 2)])
    own = make_cart(user=customer)

    services.merge_carts(guest, own)

    assert own.items.get().quantity == 2


def test_merge_on_login_adopts_the_guest_cart_when_the_customer_has_none(customer, small):
    guest = make_cart(lines=[(small, 1)])
    session = SessionStore()
    session["cart_id"] = guest.pk

    cart = services.merge_guest_cart_on_login(session, customer)

    assert cart.pk == guest.pk
    assert cart.user == customer
    assert session["cart_id"] == guest.pk


def test_merge_on_login_without_any_cart(customer):
    session = SessionStore()

    assert services.merge_guest_cart_on_login(session, customer) is None
    assert "cart_id" not in session


# ---------- purge and count ----------


def test_purge_stale_guest_carts(customer, small):
    old_guest = make_cart(lines=[(small, 1)])
    fresh_guest = make_cart()
    old_customer = make_cart(user=customer)
    long_ago = timezone.now() - timedelta(days=45)
    Cart.objects.filter(pk__in=[old_guest.pk, old_customer.pk]).update(updated_at=long_ago)

    assert services.purge_stale_guest_carts(days=30) == 1

    assert set(Cart.objects.values_list("pk", flat=True)) == {fresh_guest.pk, old_customer.pk}
    assert not CartItem.objects.exists()


def test_cart_item_count(rf, customer, small, medium):
    guest = make_cart(lines=[(small, 2), (medium, 3)])
    make_cart(user=customer, lines=[(small, 4)])
    request = guest_request(rf, cart_id=guest.pk)
    signed_in = rf.get("/")
    signed_in.user = customer
    signed_in.session = SessionStore()

    assert services.cart_item_count(request) == 5
    assert services.cart_item_count(signed_in) == 4
    assert services.cart_item_count(guest_request(rf)) == 0


def test_line_totals_use_todays_price(small):
    cart = make_cart(lines=[(small, 2)])
    small.price = Decimal("210.00")
    small.save()

    assert services.cart_lines(cart)[0].line_total == Decimal("420.00")
