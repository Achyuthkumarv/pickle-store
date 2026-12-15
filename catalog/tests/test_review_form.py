"""Customers post reviews from the product page (Phase 8). Every review waits for staff approval;
"verified purchase" is set from real orders; spam, duplicates and floods are turned away."""

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils.html import escape

from catalog.forms import ALREADY_REVIEWED, ReviewForm
from catalog.models import Review
from catalog.views import REVIEW_THANKS, REVIEWS_PER_HOUR, TOO_MANY_REVIEWS
from core.models import Testimonial as Quote  # "Test..." names look like test classes to pytest
from orders.models import OrderStatus
from orders.tests.factories import make_order

from .factories import make_category, make_product, make_review

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()
    yield
    cache.clear()


def review_url(product):
    return f"{product.get_absolute_url()}review/"


def review_data(**changes):
    data = {
        "rating": "4",
        "title": "Just like home",
        "body": "Tangy, spicy and not too oily. We finished the jar in a week.",
        "name": "Meera",
        "email": "meera@example.com",
        "website": "",
    }
    data.update(changes)
    return data


def post_review(client, product, **changes):
    return client.post(review_url(product), review_data(**changes))


def test_a_review_waits_for_approval_then_shows_with_the_rating(client):
    product = make_product()

    response = post_review(client, product)

    assert response.status_code == 302
    assert response.url == f"{product.get_absolute_url()}#reviews"
    review = Review.objects.get()
    assert (review.rating, review.name, review.email) == (4, "Meera", "meera@example.com")
    assert not review.is_approved and not review.is_verified_purchase and review.user is None
    page = client.get(product.get_absolute_url())
    assert "We finished the jar in a week." not in page.content.decode()
    assert [str(m) for m in page.context["messages"]] == [REVIEW_THANKS]

    Review.objects.filter(pk=review.pk).update(is_approved=True)

    content = client.get(product.get_absolute_url()).content.decode()
    assert "We finished the jar in a week." in content
    assert "4 out of 5 &middot; 1 review" in content


@pytest.mark.parametrize(
    ("status", "verified"),
    [
        (OrderStatus.CONFIRMED, True),
        (OrderStatus.DELIVERED, True),
        (OrderStatus.CANCELLED, False),
        (OrderStatus.PENDING_PAYMENT, False),
    ],
)
def test_verified_purchase_only_for_a_real_order_of_this_product(client, status, verified):
    product = make_product()
    other = make_product("Lemon Pickle")
    make_order(lines=[(product.variants.get(), 1)], status=status, email="Buyer@Example.com")
    make_order(lines=[(other.variants.get(), 1)], email="lemon-only@example.com")

    post_review(client, product, email="buyer@example.com")
    post_review(client, product, email="lemon-only@example.com")

    flags = dict(Review.objects.values_list("email", "is_verified_purchase"))
    assert flags == {"buyer@example.com": verified, "lemon-only@example.com": False}


def test_a_signed_in_customer_reviews_as_their_account(client, django_user_model):
    product = make_product()
    user = django_user_model.objects.create_user(
        "priya@example.com", "pw", first_name="Priya", last_name="Sharma"
    )
    # Ordered while signed in with a different contact email: the account still counts.
    make_order(lines=[(product.variants.get(), 1)], user=user, email="office@example.com")
    client.force_login(user)

    page = client.get(product.get_absolute_url())
    form = page.context["review_form"]
    assert "email" not in form.fields and form["name"].value() == "Priya Sharma"
    assert "Reviewing as <strong>priya@example.com</strong>" in page.content.decode()

    response = client.post(review_url(product), review_data(email="someone-else@example.com"))

    assert response.status_code == 302
    review = Review.objects.get()
    assert (review.user, review.email, review.is_verified_purchase) == (
        user,
        "priya@example.com",
        True,
    )


def test_a_filled_in_honeypot_looks_like_success_but_saves_nothing(client):
    product = make_product()

    response = post_review(client, product, website="https://spam.example")

    assert response.status_code == 302
    assert Review.objects.count() == 0
    page = client.get(product.get_absolute_url())
    assert [str(m) for m in page.context["messages"]] == [REVIEW_THANKS]


def test_one_review_per_email_and_product(client):
    product = make_product()
    make_review(product, email="meera@example.com", is_approved=False)

    response = post_review(client, product, email="MEERA@example.com")

    assert response.status_code == 200
    assert response.context["review_form"].non_field_errors() == [ALREADY_REVIEWED]
    assert Review.objects.count() == 1
    # The same email may review another pickle.
    assert post_review(client, make_product("Lemon Pickle")).status_code == 302


def test_two_posts_at_once_still_give_one_review(client, monkeypatch):
    """The form's check passes for both; the database's unique rule stops the second."""
    product = make_product()
    original = ReviewForm.is_valid

    def valid_then_the_other_post_lands(self):
        result = original(self)
        make_review(product, email="meera@example.com", is_approved=False)
        return result

    monkeypatch.setattr(ReviewForm, "is_valid", valid_then_the_other_post_lands)

    response = post_review(client, product)

    assert response.status_code == 200
    assert response.context["review_form"].non_field_errors() == [ALREADY_REVIEWED]
    assert Review.objects.count() == 1


def test_mistakes_come_back_on_the_product_page_with_the_form_open(client):
    product = make_product()

    response = post_review(client, product, rating="", body="Nice", email="not-an-email")

    assert response.status_code == 200
    errors = response.context["review_form"].errors
    assert errors["rating"] == ["Choose a star rating."]
    assert errors["body"] == ["Please write at least a few words (10 characters)."]
    assert "email" in errors
    content = response.content.decode()
    assert '<details class="review-toggle" open>' in content
    assert "data-error-summary" in content and 'href="#id_rating_0"' in content
    assert Review.objects.count() == 0


@pytest.mark.parametrize("rating", ["0", "6", "4.5", "five"])
def test_only_one_to_five_stars(client, rating):
    response = post_review(client, make_product(), rating=rating)

    assert response.status_code == 200 and Review.objects.count() == 0


def test_a_flood_of_reviews_is_slowed_down(client):
    products = [make_product(f"Pickle {n}") for n in range(REVIEWS_PER_HOUR + 1)]

    codes = [
        post_review(client, product, email=f"r{n}@example.com").status_code
        for n, product in enumerate(products)
    ]

    assert codes == [302] * REVIEWS_PER_HOUR + [429]
    assert Review.objects.count() == REVIEWS_PER_HOUR
    last = post_review(client, products[-1], email="late@example.com")
    assert last.context["review_message"] == TOO_MANY_REVIEWS
    assert escape(TOO_MANY_REVIEWS) in last.content.decode()


def test_the_review_address_takes_posts_only_with_a_csrf_token(client, admin_user):
    product = make_product()

    assert client.get(review_url(product)).status_code == 405
    strict = Client(enforce_csrf_checks=True)
    assert strict.post(review_url(product), review_data()).status_code == 403
    assert Review.objects.count() == 0


def test_no_reviews_for_products_customers_can_not_see(client):
    hidden = make_product(is_active=False)
    closed = make_product("Seasonal", category=make_category("Seasonal", is_active=False))

    assert post_review(client, hidden).status_code == 404
    assert post_review(client, closed).status_code == 404
    assert Review.objects.count() == 0


def test_review_text_is_escaped_on_the_product_and_home_pages(client):
    product = make_product(is_featured=True)
    attack = '<script>alert("x")</script>'
    make_review(product, name=attack, title=attack, body=attack, is_featured=True)

    for url in (product.get_absolute_url(), "/"):
        content = client.get(url).content.decode()
        assert attack not in content
        assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in content


def test_the_home_page_shows_featured_reviews_after_the_testimonials(client):
    product = make_product("Gongura Pickle")
    hidden = make_product("Old Pickle", is_active=False)
    Quote.objects.create(name="Lakshmi", text="The best avakaya outside Guntur.", rating=5)
    make_review(product, body="Sour, spicy and fresh.", is_featured=True, name="Ravi")
    make_review(product, body="Waiting for approval.", is_featured=True, is_approved=False)
    make_review(product, body="Approved but not featured.")
    make_review(hidden, body="Product no longer sold.", is_featured=True)

    content = client.get("/").content.decode()

    assert content.index("The best avakaya outside Guntur.") < content.index(
        "Sour, spicy and fresh."
    )
    assert f'on <a href="{product.get_absolute_url()}">Gongura Pickle</a>' in content
    for absent in (
        "Waiting for approval.",
        "Approved but not featured.",
        "Product no longer sold.",
    ):
        assert absent not in content


def test_the_home_page_shows_six_quotes_at_most(client):
    product = make_product()
    for n in range(4):
        Quote.objects.create(name=f"T{n}", text=f"Testimonial {n}", rating=5)
    for n in range(4):
        make_review(product, body=f"Featured review number {n}.", is_featured=True)

    response = client.get("/")

    assert len(response.context["testimonials"]) == 4
    assert len(response.context["featured_reviews"]) == 2
