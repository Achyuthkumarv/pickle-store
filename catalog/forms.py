"""The product page's review form.

Every review is saved unapproved; staff approve it in the admin before anyone sees it. Text is
cleaned the way checkout cleans it (orders.forms: no control characters, email lowercased). A
hidden "website" field catches spam bots, like the contact form's. Signed-in customers review as
their account: the review is tied to the account and its email.
Fields: https://docs.djangoproject.com/en/5.2/ref/forms/fields/
"""

from django import forms
from django.db.models import Q

from orders.forms import LowercaseEmailField, TextField

from .models import Review

ALREADY_REVIEWED = "You have already reviewed this product. Thank you!"
# What each star means, best first (the form lists 5 stars down to 1).
RATING_WORDS = {5: "Loved it", 4: "Liked it", 3: "It was OK", 2: "Not for me", 1: "Didn't like it"}
RATING_CHOICES = [
    (stars, f"{stars} star{'s' if stars > 1 else ''}: {RATING_WORDS[stars]}")
    for stars in range(5, 0, -1)
]


class ReviewForm(forms.ModelForm):
    rating = forms.TypedChoiceField(
        label="Your rating",
        choices=RATING_CHOICES,
        coerce=int,
        widget=forms.RadioSelect,
        error_messages={"required": "Choose a star rating."},
    )
    title = TextField(
        label="Headline",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Just like my grandmother's"}),
    )
    body = TextField(
        label="Your review",
        multiline=True,
        min_length=10,
        max_length=3000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="What did you like? How did you eat it?",
        error_messages={
            "required": "Please write your review.",
            "min_length": "Please write at least a few words (10 characters).",
        },
    )
    name = TextField(
        label="Your name",
        max_length=100,
        help_text="Shown with your review.",
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
        error_messages={"required": "Please enter your name."},
    )
    email = LowercaseEmailField(
        label="Email address",
        help_text="Never shown. It lets us check your order and allow one review per product.",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Please enter an email address like name@example.com.",
        },
    )
    # Honeypot: hidden from people, but spam bots fill it in. Not a model field, so never saved.
    website = forms.CharField(
        required=False,
        label="Leave this field empty",
        widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}),
    )

    class Meta:
        model = Review
        fields = ["rating", "title", "body", "name", "email"]

    def __init__(self, *args, product, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.product = product
        self.user = user if user is not None and user.is_authenticated else None
        if self.user is not None:
            # Signed in: the review uses the account's email (shown on the form, not editable).
            del self.fields["email"]
            self.fields["name"].initial = self.user.get_full_name().strip()

    @property
    def reviewer_email(self):
        if self.user is not None:
            return self.user.email
        return self.cleaned_data.get("email", "")

    @property
    def is_spam(self):
        return bool(self.cleaned_data.get("website"))

    def clean(self):
        cleaned_data = super().clean()
        email = self.reviewer_email
        # The database has the same rule (Review.Meta uniq_review_per_email); this check gives the
        # friendly message, and the view catches the rare race between two posts.
        if email and Review.objects.filter(product=self.product, email__iexact=email).exists():
            raise forms.ValidationError(ALREADY_REVIEWED, code="duplicate")
        return cleaned_data

    def save(self, commit=True):
        review = super().save(commit=False)
        review.product = self.product
        review.user = self.user
        review.email = self.reviewer_email
        review.is_approved = False  # staff approve reviews in the admin
        review.is_verified_purchase = has_bought(self.product, review.email, self.user)
        if commit:
            review.save()
        return review


def has_bought(product, email, user=None):
    """Whether this reviewer ordered the product (a confirmed order or later, never cancelled or
    unpaid): an order placed by their account, or one placed with their email address.

    Emails aren't verified (anyone can type one), so an email match is a strong hint, not proof;
    staff see the flag when approving and can untick it (Review.is_verified_purchase help text).
    """
    from orders.models import OrderItem, OrderStatus  # orders depends on catalog, not the reverse

    purchased = OrderItem.objects.filter(
        variant__product=product,
        order__status__in=[
            OrderStatus.CONFIRMED,
            OrderStatus.PROCESSING,
            OrderStatus.SHIPPED,
            OrderStatus.DELIVERED,
        ],
    )
    match = Q(order__email__iexact=email) if email else Q(pk__in=[])
    if user is not None:
        match |= Q(order__user=user)
    return purchased.filter(match).exists()
