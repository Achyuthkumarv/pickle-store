"""{% dashboard_stats %}: the stat tiles at the top of the admin index
(templates/admin/dashboard.html).

Each group of numbers is one aggregate query (conditional Count/Sum with filter=Q(...)), never a
loop over orders: https://docs.djangoproject.com/en/5.2/topics/db/aggregation/ and
https://docs.djangoproject.com/en/5.2/ref/models/conditional-expressions/#conditional-aggregation .
"Today" and "this month" are dates in the store's time zone (TIME_ZONE = "Asia/Kolkata"), the same
boundaries the order list's date filter uses (?created_at__year=...&created_at__month=...), so
every tile links to a list with exactly the orders it counts. A group only shows when the user may
view that model. Inclusion tags: https://docs.djangoproject.com/en/5.2/howto/custom-template-tags/#inclusion-tags
"""

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal

from django import template
from django.contrib import admin
from django.contrib.admin.exceptions import NotRegistered
from django.db.models import Count, F, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from cart.services import purchasable_variants
from catalog.models import Product, Review, Variant
from catalog.templatetags.money import indian_grouping, rupee
from core.models import ContactMessage, SiteConfig
from orders import workflow
from orders.badges import payment_badge, status_badge
from orders.models import Order, OrderStatus, PaymentStatus

register = template.Library()

# Orders that count as orders: confirmed onwards. Unpaid online checkouts (pending_payment) and
# cancelled orders are left out; unpaid ones have their own tile.
PLACED = [
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
]
NOT_CANCELLED = [status for status in OrderStatus.values if status != OrderStatus.CANCELLED]
# Payments that make an order a sale: paid online (also when refunded later: the refund is taken
# off), or Cash on Delivery, collected or still to collect.
SALE_PAYMENTS = [
    PaymentStatus.PAID,
    PaymentStatus.REFUNDED,
    PaymentStatus.COD_PENDING,
    PaymentStatus.COD_COLLECTED,
]
NET_SALES_HELP = (
    "Net sales: order totals minus refunds, for orders paid online or by Cash on Delivery "
    "(collected or still to collect). Unpaid and cancelled orders are not counted."
)
RECENT_ORDERS = 10


def current_time():
    """Now (a seam for the tests, which fix the date)."""
    return timezone.now()


@dataclass
class Tile:
    label: str
    value: str
    url: str
    note: str = ""
    tone: str = ""  # "", "good", "warn" or "alert": highlights a tile that needs a look
    links: list = field(default_factory=list)  # [(text, url)] under the number


@dataclass
class Group:
    title: str
    tiles: list
    help: str = ""


def count(number):
    return indian_grouping(str(number))


def plural(number, word, words=None):
    return f"{count(number)} {word if number == 1 else (words or word + 's')}"


def admin_url(name, **params):
    url = reverse(f"admin:{name}")
    return f"{url}?{urlencode(params)}" if params else url


def can_view(request, model):
    try:
        model_admin = admin.site.get_model_admin(model)
    except NotRegistered:
        return False
    return model_admin.has_view_permission(request)


def order_groups(now):
    today = timezone.localtime(now).date()
    day_start = timezone.make_aware(datetime.combine(today, time.min))
    month_start = timezone.make_aware(datetime.combine(today.replace(day=1), time.min))
    placed, sale = (
        Q(status__in=PLACED),
        Q(payment_status__in=SALE_PAYMENTS, status__in=NOT_CANCELLED),
    )
    this_month, from_today = Q(created_at__gte=month_start), Q(created_at__gte=day_start)
    net = F("total") - F("refunded_amount")
    zero = Decimal("0.00")
    stats = Order.objects.aggregate(
        today=Count("pk", filter=placed & from_today),
        month=Count("pk", filter=placed & this_month),
        all_time=Count("pk", filter=placed),
        sales_month=Sum(net, filter=sale & this_month, default=zero),
        sales_all=Sum(net, filter=sale, default=zero),
        confirmed=Count("pk", filter=Q(status=OrderStatus.CONFIRMED)),
        processing=Count("pk", filter=Q(status=OrderStatus.PROCESSING)),
        shipped=Count("pk", filter=Q(status=OrderStatus.SHIPPED)),
        delivered=Count("pk", filter=Q(status=OrderStatus.DELIVERED)),
        attention=Count("pk", filter=Q(needs_attention=True)),
        unpaid=Count("pk", filter=workflow.unpaid_overdue(now)),
        cash_count=Count("pk", filter=workflow.cash_to_collect()),
        cash_total=Sum("total", filter=workflow.cash_to_collect(), default=zero),
    )
    orders = "orders_order_changelist"
    day = {"created_at__year": today.year, "created_at__month": today.month}
    placed_param = {"status__in": ",".join(PLACED)}
    sale_params = {
        "payment_status__in": ",".join(SALE_PAYMENTS),
        "status__in": ",".join(NOT_CANCELLED),
    }
    to_fulfil = stats["confirmed"] + stats["processing"]
    return [
        Group(
            "Orders and sales",
            [
                Tile(
                    "Orders today",
                    count(stats["today"]),
                    admin_url(orders, **day, created_at__day=today.day, **placed_param),
                ),
                Tile(
                    "Orders this month",
                    count(stats["month"]),
                    admin_url(orders, **day, **placed_param),
                ),
                Tile("Total orders", count(stats["all_time"]), admin_url(orders, **placed_param)),
                Tile(
                    "Net sales this month",
                    rupee(stats["sales_month"]),
                    admin_url(orders, **day, **sale_params),
                ),
                Tile(
                    "Net sales, all time",
                    rupee(stats["sales_all"]),
                    admin_url(orders, **sale_params),
                ),
            ],
            help=f"{NET_SALES_HELP} Orders: confirmed, processing, shipped or delivered.",
        ),
        Group(
            "Orders to act on",
            [
                Tile(
                    "To pack and ship",
                    count(to_fulfil),
                    admin_url(orders, todo="fulfil"),
                    tone="good" if to_fulfil else "",
                    links=[
                        (
                            f"{count(stats['confirmed'])} confirmed",
                            admin_url(orders, status__exact="confirmed"),
                        ),
                        (
                            f"{count(stats['processing'])} processing",
                            admin_url(orders, status__exact="processing"),
                        ),
                    ],
                ),
                Tile(
                    "Needs attention",
                    count(stats["attention"]),
                    admin_url(orders, needs_attention__exact=1),
                    tone="alert" if stats["attention"] else "",
                    note="Payment or stock problems to check",
                ),
                Tile(
                    "Unpaid for over an hour",
                    count(stats["unpaid"]),
                    admin_url(orders, todo="unpaid"),
                    tone="warn" if stats["unpaid"] else "",
                    note="Online orders waiting for payment",
                ),
                Tile(
                    "Shipped",
                    count(stats["shipped"]),
                    admin_url(orders, status__exact="shipped"),
                    note="On the way to the customer",
                ),
                Tile(
                    "Delivered",
                    count(stats["delivered"]),
                    admin_url(orders, status__exact="delivered"),
                    note="Completed orders",
                ),
                Tile(
                    "Cash to collect",
                    rupee(stats["cash_total"]),
                    admin_url(orders, todo="cash"),
                    tone="warn" if stats["cash_count"] else "",
                    note=(
                        f"{plural(stats['cash_count'], 'Cash on Delivery order')} sent out, "
                        "cash not yet recorded"
                    ),
                ),
            ],
        ),
    ]


def stock_tiles(request, threshold):
    tiles = []
    if can_view(request, Product):
        # What customers see in the shop: Product.objects.active() (an active product in an active
        # category with at least one active size); the product list's "in the shop" filter
        # (catalog.admin.InShopFilter) lists the same products.
        visible = Product.objects.active().count()
        tiles.append(
            Tile(
                "Products in the shop",
                count(visible),
                admin_url("catalog_product_changelist", in_shop="yes"),
                note="Visible to customers",
            )
        )
    if can_view(request, Variant):
        # Sizes customers can buy (cart.services.purchasable_variants), exactly what the Stock &
        # prices list's stock filter (catalog.admin.LowStockFilter) shows.
        stock = purchasable_variants().aggregate(
            low=Count("pk", filter=Q(stock__lte=threshold)),
            out=Count("pk", filter=Q(stock=0)),
        )
        variants = "catalog_variant_changelist"
        tiles += [
            Tile(
                "Low stock",
                count(stock["low"]),
                admin_url(variants, stock_level="low"),
                tone="warn" if stock["low"] else "",
                note=f"Sizes with {threshold} or fewer jars, sold-out ones included",
            ),
            Tile(
                "Out of stock",
                count(stock["out"]),
                admin_url(variants, stock_level="out"),
                tone="alert" if stock["out"] else "",
                note="Sizes customers can't buy right now",
            ),
        ]
    return tiles


def inbox_tiles(request):
    tiles = []
    if can_view(request, ContactMessage):
        unread = ContactMessage.objects.filter(is_read=False).count()
        tiles.append(
            Tile(
                "Unread messages",
                count(unread),
                admin_url("core_contactmessage_changelist", is_read__exact=0),
                tone="warn" if unread else "",
                note="From the contact form",
            )
        )
    if can_view(request, Review):
        waiting = Review.objects.filter(is_approved=False).count()
        tiles.append(
            Tile(
                "Reviews to approve",
                count(waiting),
                admin_url("catalog_review_changelist", is_approved__exact=0),
                tone="warn" if waiting else "",
                note="Hidden until you approve them",
            )
        )
    tiles += whatsapp_tiles(request)
    return tiles


def whatsapp_tiles(request):
    """Customers' unread WhatsApp messages and updates that failed, while WhatsApp updates are
    switched on (no queries otherwise; the WhatsApp pages stay in the menu either way)."""
    from notifications.models import WhatsAppMessage, WhatsAppReply

    if not request.site_config.whatsapp_updates_enabled:
        return []
    tiles = []
    if can_view(request, WhatsAppReply):
        unread = WhatsAppReply.objects.filter(is_read=False).count()
        tiles.append(
            Tile(
                "WhatsApp messages",
                count(unread),
                admin_url("notifications_whatsappreply_changelist", is_read__exact=0),
                tone="warn" if unread else "",
                note="Unread, from customers",
            )
        )
    if can_view(request, WhatsAppMessage):
        failed = WhatsAppMessage.objects.filter(status=WhatsAppMessage.Status.FAILED).count()
        tiles.append(
            Tile(
                "WhatsApp updates failed",
                count(failed),
                admin_url("notifications_whatsappmessage_changelist", status__exact="failed"),
                tone="alert" if failed else "",
                note="Customers still got the email",
            )
        )
    return tiles


def recent_orders(limit=RECENT_ORDERS):
    """The latest `limit` orders (one query, sliced in SQL) with their badges, newest first."""
    latest = Order.objects.only(
        "number",
        "created_at",
        "full_name",
        "total",
        "status",
        "payment_method",
        "payment_status",
        "refunded_amount",
        "razorpay_payment_id",
        "needs_attention",
    ).order_by("-created_at", "-pk")[:limit]
    return [
        {
            "order": order,
            "url": reverse("admin:orders_order_change", args=[order.pk]),
            "status": status_badge(order),
            "payment": payment_badge(order),
        }
        for order in latest
    ]


@register.inclusion_tag("admin/_dashboard_stats.html", takes_context=True)
def dashboard_stats(context):
    request = context["request"]
    config = getattr(request, "site_config", None) or SiteConfig.get()
    groups, recent = [], []
    if can_view(request, Order):
        groups += order_groups(current_time())
        recent = recent_orders()
    catalog = stock_tiles(request, config.low_stock_threshold) + inbox_tiles(request)
    if catalog:
        groups.append(Group("Products, messages and reviews", catalog))
    return {"groups": groups, "recent_orders": recent}
