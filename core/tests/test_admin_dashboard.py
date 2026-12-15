"""The admin dashboard: stat tiles against known orders, their links, and who sees them."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone

from catalog.models import Review
from catalog.tests.factories import make_product, make_review, make_variant
from core.models import ContactMessage, SiteConfig
from orders.models import Order
from orders.tests.factories import make_order

pytestmark = pytest.mark.django_db

IST = ZoneInfo("Asia/Kolkata")
# The dashboard's clock for these tests: Thursday 25 September 2026, 10:00 in India.
NOW = datetime(2026, 9, 25, 10, 0, tzinfo=IST)


@pytest.fixture
def clock(monkeypatch):
    """timezone.now() is NOW everywhere (dashboard, list filters), so "today", "this month" and
    "over an hour ago" don't depend on when the tests run."""
    monkeypatch.setattr(timezone, "now", lambda: NOW)
    return NOW


def placed(when, **fields):
    """An order written straight to the database, created at `when` (India time)."""
    order = make_order(**fields)
    Order.objects.filter(pk=order.pk).update(created_at=when)
    order.refresh_from_db()
    return order


def at(day, hour, minute=0, month=9):
    return datetime(2026, month, day, hour, minute, tzinfo=IST)


@pytest.fixture
def orders(clock):
    online, cod = "razorpay", "cod"
    return {
        # Today (25 September): a new COD order, and an online order already shipped.
        "a": placed(at(25, 9), total=Decimal("498.00"), payment_method=cod),
        "b": placed(
            at(25, 0, 30),
            total=Decimal("458.00"),
            payment_method=online,
            payment_status="paid",
            status="shipped",
        ),
        # Earlier this month.
        "c": placed(
            at(3, 12),
            total=Decimal("600.00"),
            refunded_amount=Decimal("100.00"),
            payment_method=online,
            payment_status="paid",
            status="delivered",
        ),
        "d": placed(
            at(1, 0, 5),
            total=Decimal("300.00"),
            payment_method=cod,
            payment_status="cod_collected",
            status="delivered",
        ),
        "j": placed(
            at(10, 11),
            total=Decimal("200.00"),
            refunded_amount=Decimal("200.00"),
            payment_method=online,
            payment_status="refunded",
            status="shipped",
        ),
        "k": placed(
            at(20, 18),
            total=Decimal("350.00"),
            payment_method=cod,
            status="processing",
            needs_attention=True,
        ),
        "l": placed(at(15, 9), total=Decimal("150.00"), payment_method=cod, status="shipped"),
        # Last month, five minutes before midnight India time: all time only.
        "e": placed(
            at(31, 23, 55, month=8),
            total=Decimal("1000.00"),
            payment_method=online,
            payment_status="paid",
            status="delivered",
        ),
        # Never counted as orders or sales.
        "f": placed(
            at(25, 8),
            total=Decimal("250.00"),
            refunded_amount=Decimal("250.00"),
            payment_method=online,
            payment_status="refunded",
            status="cancelled",
        ),
        "g": placed(at(24, 20), total=Decimal("120.00"), payment_method=cod, status="cancelled"),
        "h": placed(
            at(25, 8, 30), total=Decimal("289.00"), payment_method=online, status="pending_payment"
        ),
        "i": placed(
            at(25, 9, 30), total=Decimal("199.00"), payment_method=online, status="pending_payment"
        ),
    }


def tiles(response):
    """{label: Tile} from the dashboard's context."""
    return {tile.label: tile for group in response.context["groups"] for tile in group.tiles}


def listed(client, url):
    return {order.number for order in client.get(url).context["cl"].result_list}


def test_the_dashboard_is_for_staff_only(client, django_user_model):
    customer = django_user_model.objects.create_user("buyer@example.com", "pw")

    anonymous = client.get("/manage/")
    client.force_login(customer)
    logged_in = client.get("/manage/")

    for response in (anonymous, logged_in):
        assert response.status_code == 302
        assert response.url.startswith("/manage/login/?next=/manage/")


def test_order_and_sales_numbers_match_the_orders(admin_client, orders):
    response = admin_client.get("/manage/")

    assert response.status_code == 200
    shown = {label: tile.value for label, tile in tiles(response).items()}
    assert shown["Orders today"] == "2"  # a, b (f cancelled; h, i unpaid)
    assert shown["Orders this month"] == "7"  # a, b, c, d, j, k, l
    assert shown["Total orders"] == "8"  # ... and e
    # 498 + 458 + (600 - 100) + 300 + (200 - 200) + 350 + 150; then e's 1000.
    assert shown["Net sales this month"] == "₹2,256"
    assert shown["Net sales, all time"] == "₹3,256"
    assert shown["To pack and ship"] == "2"  # a (confirmed), k (processing)
    assert shown["Needs attention"] == "1"
    assert shown["Unpaid for over an hour"] == "1"  # h; i is 30 minutes old
    assert shown["Shipped"] == "3"  # b, j, l
    assert shown["Delivered"] == "3"  # c, d, e
    assert shown["Cash to collect"] == "₹150"  # l: COD, shipped, cash not recorded
    content = response.content.decode()
    assert "Net sales: order totals minus refunds" in content
    assert "Recent orders" in content


def test_every_order_tile_links_to_exactly_the_orders_it_counts(admin_client, orders):
    shown = tiles(admin_client.get("/manage/"))
    numbers = {key: order.number for key, order in orders.items()}

    def expect(*keys):
        return {numbers[key] for key in keys}

    assert listed(admin_client, shown["Orders today"].url) == expect("a", "b")
    assert listed(admin_client, shown["Orders this month"].url) == expect(
        "a", "b", "c", "d", "j", "k", "l"
    )
    assert listed(admin_client, shown["Total orders"].url) == expect(
        "a", "b", "c", "d", "j", "k", "l", "e"
    )
    assert listed(admin_client, shown["Net sales this month"].url) == expect(
        "a", "b", "c", "d", "j", "k", "l"
    )
    assert listed(admin_client, shown["Net sales, all time"].url) == expect(
        "a", "b", "c", "d", "j", "k", "l", "e"
    )
    assert listed(admin_client, shown["To pack and ship"].url) == expect("a", "k")
    confirmed, processing = shown["To pack and ship"].links
    assert confirmed[0] == "1 confirmed" and listed(admin_client, confirmed[1]) == expect("a")
    assert processing[0] == "1 processing" and listed(admin_client, processing[1]) == expect("k")
    assert listed(admin_client, shown["Needs attention"].url) == expect("k")
    assert listed(admin_client, shown["Unpaid for over an hour"].url) == expect("h")
    assert listed(admin_client, shown["Shipped"].url) == expect("b", "j", "l")
    assert listed(admin_client, shown["Delivered"].url) == expect("c", "d", "e")
    assert listed(admin_client, shown["Cash to collect"].url) == expect("l")


def test_recent_orders_are_the_latest_ten_with_badges(admin_client, orders):
    response = admin_client.get("/manage/")

    recent = response.context["recent_orders"]
    newest_first = ["i", "a", "h", "f", "b", "g", "k", "l", "j", "c"]
    assert [row["order"].number for row in recent] == [orders[key].number for key in newest_first]
    assert "store-badge--wait" in recent[0]["status"]  # i: awaiting payment
    assert "store-badge--new" in recent[1]["status"]  # a: confirmed
    content = response.content.decode()
    a = orders["a"]
    assert f'href="/manage/orders/order/{a.pk}/change/">{a.number}</a>' in content


def test_stock_messages_and_reviews_tiles(admin_client, clock):
    config = SiteConfig.get()
    config.low_stock_threshold = 5
    config.save()
    pickle = make_product("Garlic Pickle", price=None)
    make_variant(pickle, size_label="250 g", stock=3)  # low
    make_variant(pickle, size_label="500 g", stock=0)  # out (and low)
    make_variant(pickle, size_label="1 kg", stock=20)
    make_variant(pickle, size_label="2 kg", stock=0, is_active=False)  # not on sale
    hidden = make_product("Old Pickle", price=None, is_active=False)
    make_variant(hidden, size_label="250 g", stock=0)  # its product is hidden
    ContactMessage.objects.create(name="A", email="a@example.com", message="Hi")
    ContactMessage.objects.create(name="B", email="b@example.com", message="Hello")
    ContactMessage.objects.create(name="C", email="c@example.com", message="Read", is_read=True)
    make_review(pickle, is_approved=False)
    make_review(pickle, is_approved=True)

    shown = tiles(admin_client.get("/manage/"))

    assert shown["Products in the shop"].value == "1"
    assert shown["Low stock"].value == "2"
    assert shown["Out of stock"].value == "1"
    assert shown["Unread messages"].value == "2"
    assert shown["Reviews to approve"].value == "1"
    assert shown["Low stock"].note == "Sizes with 5 or fewer jars, sold-out ones included"

    def labels(url):
        return {str(item) for item in admin_client.get(url).context["cl"].result_list}

    assert labels(shown["Low stock"].url) == {"Garlic Pickle — 250 g", "Garlic Pickle — 500 g"}
    assert labels(shown["Out of stock"].url) == {"Garlic Pickle — 500 g"}
    assert labels(shown["Products in the shop"].url) == {"Garlic Pickle"}
    assert labels(shown["Unread messages"].url) == {"A <a@example.com>", "B <b@example.com>"}
    assert len(labels(shown["Reviews to approve"].url)) == 1
    assert Review.objects.filter(is_approved=False).count() == 1


def test_today_starts_at_midnight_in_india(admin_client, clock):
    placed(at(25, 0, 1), total=Decimal("100.00"))  # 18:31 UTC on the 24th
    placed(at(24, 23, 59), total=Decimal("100.00"))  # still yesterday in India

    shown = tiles(admin_client.get("/manage/"))

    assert shown["Orders today"].value == "1"
    assert shown["Orders this month"].value == "2"


def test_the_dashboard_uses_a_fixed_number_of_queries(
    admin_client, orders, django_assert_num_queries
):
    admin_client.get("/manage/")  # warm up the session and the site settings
    for number in range(5):
        placed(at(25, 9, number + 1), total=Decimal("100.00"))

    with django_assert_num_queries(12) as captured:
        admin_client.get("/manage/")

    order_queries = [q["sql"] for q in captured.captured_queries if '"orders_order"' in q["sql"]]
    assert len(order_queries) == 2  # one aggregate for every order tile, one for recent orders


def test_tiles_follow_the_users_permissions(client, django_user_model, orders):
    catalog_only = django_user_model.objects.create_user("stock@example.com", "pw", is_staff=True)
    catalog_only.user_permissions.add(Permission.objects.get(codename="view_variant"))
    client.force_login(catalog_only)

    response = client.get("/manage/")

    assert set(tiles(response)) == {"Low stock", "Out of stock"}
    assert response.context["recent_orders"] == []
    assert "Net sales" not in response.content.decode()


def test_product_and_stock_tiles_count_only_what_customers_can_see(admin_client, clock):
    """A hidden category, a product with no active size, or an inactive product never counts,
    and each tile's link lists exactly what it counts (catalog.admin InShopFilter and
    LowStockFilter use the same rules as the shop)."""
    from catalog.tests.factories import make_category

    config = SiteConfig.get()
    config.low_stock_threshold = 5
    config.save()
    shown_product = make_product("Lemon Pickle", price=None)
    make_variant(shown_product, size_label="250 g", stock=2)  # low, on sale
    hidden_category = make_category("Seasonal", is_active=False)
    in_hidden = make_product("Mango Pickle", category=hidden_category, price=None)
    make_variant(in_hidden, size_label="250 g", stock=0)  # sold out, but nobody can see it
    no_sizes = make_product("Amla Pickle", price=None)
    make_variant(no_sizes, size_label="250 g", stock=0, is_active=False)

    shown = tiles(admin_client.get("/manage/"))

    assert shown["Products in the shop"].value == "1"
    assert shown["Low stock"].value == "1"
    assert shown["Out of stock"].value == "0"

    def labels(url):
        return {str(item) for item in admin_client.get(url).context["cl"].result_list}

    assert labels(shown["Products in the shop"].url) == {"Lemon Pickle"}
    assert labels(shown["Low stock"].url) == {"Lemon Pickle — 250 g"}
    assert labels(shown["Out of stock"].url) == set()
    hidden = labels("/manage/catalog/product/?in_shop=no")
    assert hidden == {"Mango Pickle", "Amla Pickle"}
