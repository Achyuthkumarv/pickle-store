"""
Custom user with email login, following "A full example" in
https://docs.djangoproject.com/en/5.2/topics/auth/customizing/
Always refer to it through settings.AUTH_USER_MODEL or get_user_model().

Emails are one identity whatever their case: they are stored in lower case (the manager, the
model's clean() and save()), a functional unique constraint on Lower("email") refuses a second
account that differs only in case, and logging in matches through the same Lower("email").
https://docs.djangoproject.com/en/5.2/ref/models/constraints/#expressions

Saved delivery addresses (Address) belong to a user; checkout can use them (Phase 6).
"""

import unicodedata

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models, transaction
from django.db.models import Q, Value
from django.db.models.functions import Lower

from core.templatetags.phone import format_phone
from orders.constants import INDIAN_STATES

# Every refusal of an email that already has an account says this, whatever caught it (the forms,
# the admin, the model's unique checks): it names no account and no other detail.
EMAIL_TAKEN = "There's already an account with this email address."
EMAIL_TAKEN_CODE = "email_taken"


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        """The whole address in NFKC form and lower case (Django only lowers the domain):
        "Asha@Example.COM", "asha@example.com" and a fullwidth "ａsha@example.com" are the same
        customer. AbstractUser.clean() calls this too, so model forms store this form. Forms for
        accounts also require the result to be plain ASCII (accounts.forms.AccountEmailField)."""
        email = unicodedata.normalize("NFKC", email or "")
        return super().normalize_email(email).lower()

    def with_email(self, email):
        """Users with this email in any case: LOWER(email) = LOWER(%s), the expression the
        unique constraint covers, so at most one row matches and the index can be used."""
        return self.alias(email_lower=Lower("email")).filter(
            email_lower=Lower(Value(str(email or "")))
        )

    def get_by_natural_key(self, username):
        # ModelBackend.authenticate() and createsuperuser look users up through this, so
        # "Asha@Example.com" logs in as asha@example.com.
        return self.with_email(username).get()

    async def aget_by_natural_key(self, username):
        return await self.with_email(username).aget()

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("Users must have an email address")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    username = None
    email = models.EmailField("email address", unique=True, error_messages={"unique": EMAIL_TAKEN})
    phone = models.CharField(max_length=15, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []  # createsuperuser asks for the email and the password only

    objects = UserManager()

    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"
        constraints = [
            # One account per email whatever the case. Model validation (the admin's forms)
            # reports it as a form error; accounts.migrations.0003 lowered the existing rows.
            models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_email_ci_unique",
                violation_error_message=EMAIL_TAKEN,
                violation_error_code=EMAIL_TAKEN_CODE,
            ),
        ]

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        # Every path that saves a user (the shell, fixtures, admin actions) stores the email in
        # lower case, not only the ones that go through the manager or a form.
        self.email = type(self).objects.normalize_email(self.email)
        super().save(*args, **kwargs)

    @property
    def greeting_name(self):
        """What the account pages call the customer: the first name, else the email's name."""
        return self.first_name or self.email.split("@")[0]


class Address(models.Model):
    """A delivery address kept in the customer's address book.

    The same fields as an order's delivery details (orders.Order), so checkout copies them
    across as they are: the recipient's name and 10-digit mobile number, two street lines, the
    town, the state (ISO code from orders/constants.py) and the 6-digit PIN code. A customer with
    addresses has exactly one default one (accounts.services keeps it that way; save() moves it).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="addresses"
    )
    full_name = models.CharField(max_length=100)
    phone = models.CharField("mobile number", max_length=10, help_text="10 digits, no +91.")
    line1 = models.CharField("flat, house no., building", max_length=200)
    line2 = models.CharField("area, street, landmark", max_length=200, blank=True)
    city = models.CharField("town / city", max_length=100)
    state = models.CharField(max_length=2, choices=INDIAN_STATES)
    pincode = models.CharField("PIN code", max_length=6)
    is_default = models.BooleanField("default address", default=False)

    # The fields checkout fills in from a saved address (orders.forms.CheckoutForm).
    CHECKOUT_FIELDS = ("full_name", "phone", "line1", "line2", "city", "state", "pincode")

    class Meta:
        ordering = ["-is_default", "-id"]
        verbose_name_plural = "addresses"
        constraints = [
            # At most one default per customer (partial unique index); save() clears the old
            # default first. https://docs.djangoproject.com/en/5.2/ref/models/constraints/#condition
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_default=True),
                name="accounts_address_one_default_per_user",
            ),
        ]

    def __str__(self):
        return ", ".join([self.full_name, self.line1, self.city, self.pincode])

    def save(self, *args, **kwargs):
        """Saving a default address clears the customer's other default in the same transaction.

        The customer's row is locked first, so two tabs choosing different defaults at the same
        moment take turns instead of breaking the one-default constraint.
        """
        with transaction.atomic():
            if self.is_default:
                customers = get_user_model()._default_manager.select_for_update()
                list(customers.filter(pk=self.user_id).values("pk"))
                others = Address.objects.filter(user_id=self.user_id, is_default=True)
                if self.pk is not None:
                    others = others.exclude(pk=self.pk)
                others.update(is_default=False)
            super().save(*args, **kwargs)

    def validate_constraints(self, exclude=None):
        # The one-default rule is kept by save(), which clears the old default before writing the
        # new one. Checked by a model form it would refuse every change of default, because the
        # old default is still marked in the database at that point.
        return super().validate_constraints(exclude={*(exclude or ()), "is_default"})

    @property
    def state_name(self):
        return self.get_state_display()

    @property
    def phone_display(self):
        """ "+91 98765 43210" (templates use the same {{ value|phone }} filter)."""
        return format_phone(self.phone)

    @property
    def street_lines(self):
        """The lines under the name on a parcel: street lines, then town, state and PIN."""
        lines = [self.line1]
        if self.line2:
            lines.append(self.line2)
        lines.append(f"{self.city}, {self.state_name} {self.pincode}")
        return lines

    def checkout_data(self):
        """{field: value} for the checkout form's name, mobile number and address fields."""
        return {name: getattr(self, name) for name in self.CHECKOUT_FIELDS}
