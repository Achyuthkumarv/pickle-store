"""Create the SiteConfig row and the four policy pages when they are missing.

Idempotent: existing rows are never modified, so the client's edits in admin are safe.
https://docs.djangoproject.com/en/5.2/howto/custom-management-commands/
"""

from django.core.management.base import BaseCommand

from core.models import Page, SiteConfig

NOTICE = (
    '<p class="notice"><strong>REPLACE WITH CLIENT TEXT.</strong> '
    "This is a starting template, not legal advice. Edit it in the admin "
    "(Store content &rsaquo; Pages) before the store goes live and fill in everything "
    "shown in [square brackets].</p>\n"
)

POLICY_PAGES = [
    (
        "shipping-policy",
        "Shipping Policy",
        NOTICE
        + """<h2>Where we ship</h2>
<p>We ship to addresses across India. Enter your 6-digit pincode at checkout. If our courier
partners cannot deliver to your area, we will contact you and refund the full amount.</p>
<h2>Dispatch time</h2>
<p>Orders are packed and dispatched within [1&ndash;2] working days of confirmation. Pickles are
made in small batches, so we will let you know if an item needs a little longer.</p>
<h2>Delivery time</h2>
<p>Most orders arrive within [3&ndash;5] working days of dispatch. Remote areas can take longer.</p>
<h2>Shipping charges</h2>
<p>A flat charge of &#8377;[60] applies to orders below &#8377;[999]; orders of &#8377;[999] or
more ship free. The exact amount is always shown in your cart before you pay.</p>
<h2>Tracking</h2>
<p>When your order ships we email you the courier name and tracking number.</p>
<h2>Damaged in transit</h2>
<p>If a jar arrives broken or leaking, send us a photo within [48 hours] of delivery and we will
replace it or refund it. See our Refund Policy for details.</p>
""",
    ),
    (
        "refund-policy",
        "Refund & Cancellation Policy",
        NOTICE
        + """<h2>Cancelling an order</h2>
<p>You can cancel an order before it is dispatched by contacting us with your order number.
Prepaid orders cancelled before dispatch are refunded in full.</p>
<h2>Returns</h2>
<p>Pickles are food products, so we cannot accept returns of opened jars or of orders that
arrived in good condition.</p>
<h2>Damaged, leaking or wrong items</h2>
<p>If your order arrives damaged, leaking or incorrect, contact us within [48 hours] of delivery
with your order number and photos. We will send a replacement or issue a refund.</p>
<h2>Refund timeline</h2>
<p>Approved refunds are made to the original payment method within [5&ndash;7] working days.
Cash-on-delivery orders are refunded by [UPI or bank transfer].</p>
<h2>Contact</h2>
<p>For any refund or cancellation request, write to [support email] or message us on
[WhatsApp number].</p>
""",
    ),
    (
        "privacy-policy",
        "Privacy Policy",
        NOTICE
        + """<h2>What we collect</h2>
<p>When you place an order or contact us we collect your name, email address, phone number and
delivery address. Our servers also record basic technical information such as your browser type.</p>
<h2>How we use it</h2>
<p>We use your information to process and deliver orders, send order updates, answer your
questions and improve the store. We do not sell your personal information.</p>
<h2>Payments</h2>
<p>Online payments are processed securely by Razorpay. We never see or store your full card,
UPI or net-banking details.</p>
<h2>Cookies</h2>
<p>We use essential cookies to keep your cart and sign-in working[, and analytics cookies to
understand how the site is used].</p>
<h2>Your choices</h2>
<p>You can ask us to correct or delete your personal information at any time by contacting us.</p>
<h2>Grievance officer</h2>
<p>[Name], [email address], [phone number], [business address].</p>
""",
    ),
    (
        "terms",
        "Terms & Conditions",
        NOTICE
        + """<h2>About these terms</h2>
<p>This website is operated by [business name], [business address]. By using the site or placing
an order you agree to these terms.</p>
<h2>Products and prices</h2>
<p>All prices are in Indian Rupees and include applicable taxes. Homemade products can vary
slightly in colour and texture from batch to batch.</p>
<h2>Orders</h2>
<p>An order is confirmed when payment succeeds or a cash-on-delivery order is accepted. If an
item becomes unavailable we will cancel it and refund any amount paid for it.</p>
<h2>Storage and use</h2>
<p>Follow the storage instructions on each product and always use a clean, dry spoon.</p>
<h2>Liability</h2>
<p>[Limitation of liability wording.]</p>
<h2>Governing law</h2>
<p>These terms are governed by the laws of India. Courts at [city] have exclusive jurisdiction.</p>
""",
    ),
]


class Command(BaseCommand):
    help = "Create the SiteConfig row and the four policy pages if they are missing (idempotent)."

    def handle(self, *args, **options):
        config_existed = SiteConfig.objects.filter(pk=1).exists()
        SiteConfig.get()

        created = 0
        for slug, title, body in POLICY_PAGES:
            _, was_created = Page.objects.get_or_create(
                slug=slug, defaults={"title": title, "body": body, "is_published": True}
            )
            created += int(was_created)

        config_state = "already present" if config_existed else "created"
        self.stdout.write(
            self.style.SUCCESS(
                f"SiteConfig {config_state}. Policy pages: {created} created, "
                f"{len(POLICY_PAGES) - created} already present."
            )
        )
