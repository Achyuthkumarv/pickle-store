"""Account forms: register, log in (the shop's and the admin's), profile, the address book, the
password forms and the admin's user forms.

They reuse checkout's clean-up and validation (orders/forms.py): emails lose control characters
and are lower-cased (LowercaseEmailField), mobile numbers become the 10 digits of an Indian mobile
("+91 98765-43210", "९८७६५४३२१०" -> "9876543210", MobileNumberField), and the address fields are
copies of checkout's own fields, so a saved address always passes checkout's checks. Account
emails must also be plain ASCII after NFKC (AccountEmailField), and every refusal of an email that
already has an account says the same neutral sentence (accounts.models.EMAIL_TAKEN).
Auth forms: https://docs.djangoproject.com/en/5.2/topics/auth/default/#built-in-forms
Custom users and the built-in forms: https://docs.djangoproject.com/en/5.2/topics/auth/customizing/#custom-users-and-the-built-in-auth-forms
"""

import copy
import unicodedata

from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import forms as auth_forms
from django.contrib.auth import get_user_model
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.forms.utils import ErrorDict

from core.forms import ContactForm
from orders.forms import CheckoutForm, LowercaseEmailField, MobileNumberField, TextField

from .models import EMAIL_TAKEN, EMAIL_TAKEN_CODE, Address
from .throttle import MAX_EMAIL_LENGTH, OVERLONG, TOO_MANY, TOO_MANY_LOGINS, check_login_attempt

UserModel = get_user_model()

# The validators in settings.AUTH_PASSWORD_VALIDATORS, in plain words (Django's own help text is
# an HTML list, which doesn't belong in the one-line hint under a field).
PASSWORD_HELP = (
    "At least 8 characters. Avoid common passwords, ones made only of numbers or ones like your "
    "email address."
)
INVALID_LOGIN = (
    "That email address and password don't match an account. Please check them and try again."
)
EMAIL_NOT_PLAIN = (
    "Please type your email address with plain letters (a to z), digits and symbols such as "
    ". _ - + only. Letters with accents or from other alphabets can't be used."
)


class AccountEmailField(LowercaseEmailField):
    """The email address of an account: NFKC form, lower case, and plain ASCII.

    NFKC turns compatibility forms into plain letters (a fullwidth "ａ", the long "ſ", the Kelvin
    sign "K"), so they can't make a second account look like another one's; anything still not
    ASCII afterwards (a dotless "ı", a dotted "İ", Cyrillic or Greek letters that look Latin) is
    refused with EMAIL_NOT_PLAIN. Django's EmailValidator lets such letters through, because
    Python's case-insensitive [a-z] matches them.
    https://docs.python.org/3/library/unicodedata.html#unicodedata.normalize
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Email address")
        kwargs.setdefault("max_length", MAX_EMAIL_LENGTH)
        kwargs.setdefault(
            "widget",
            forms.EmailInput(
                attrs={"autocomplete": "email", "spellcheck": "false", "autocapitalize": "none"}
            ),
        )
        kwargs["error_messages"] = {
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address, for example name@example.com.",
            **kwargs.get("error_messages", {}),
        }
        super().__init__(**kwargs)

    def to_python(self, value):
        if value not in self.empty_values:
            value = unicodedata.normalize("NFKC", str(value))
        return super().to_python(value)

    def validate(self, value):
        super().validate(value)
        if value and not value.isascii():
            raise ValidationError(EMAIL_NOT_PLAIN, code="not_plain")


def email_taken(email, exclude_pk=None):
    """True when another account has this email in any case (the lookup logging in uses)."""
    users = UserModel._default_manager.with_email(email)
    if exclude_pk is not None:
        users = users.exclude(pk=exclude_pk)
    return users.exists()


def taken_error():
    return ValidationError(EMAIL_TAKEN, code=EMAIL_TAKEN_CODE)


class OneTakenEmailErrorMixin:
    """For model forms with the account email: however a taken email is noticed (the form's own
    check, or, when another request created the account a moment later, the model's unique field
    and its case-insensitive constraint), the form says EMAIL_TAKEN once, under the email field."""

    def _post_clean(self):
        super()._post_clean()
        taken = self.has_error("email", "unique") or self.has_error(
            NON_FIELD_ERRORS, EMAIL_TAKEN_CODE
        )
        if not taken:
            return
        others = [
            error
            for error in self.errors.get(NON_FIELD_ERRORS, self.error_class()).as_data()
            if error.code != EMAIL_TAKEN_CODE
        ]
        self._errors.pop(NON_FIELD_ERRORS, None)
        self._errors.pop("email", None)
        if others:
            self.add_error(None, others)
        self.add_error("email", taken_error())


def _mobile_field(help_text):
    return MobileNumberField(
        label="Mobile number",
        max_length=20,
        required=False,
        help_text=help_text,
        widget=forms.TextInput(
            attrs={"autocomplete": "tel-national", "inputmode": "tel", "type": "tel"}
        ),
    )


def _name_field(label, autocomplete, required=True):
    return TextField(
        label=label,
        max_length=150,
        required=required,
        widget=forms.TextInput(attrs={"autocomplete": autocomplete}),
        error_messages={"required": f"Please enter your {label.lower()}."},
    )


def _checkout_field(name):
    """A fresh copy of checkout's field: the same label, clean-up and validators."""
    return copy.deepcopy(CheckoutForm.base_fields[name])


def valid_email_or_blank(value):
    """A clean account email address, or "" when `value` isn't one (the ?email= link)."""
    try:
        return AccountEmailField().clean(value)
    except ValidationError:
        return ""


def _plain_password_help(form, *names):
    for name in names:
        form.fields[name].help_text = PASSWORD_HELP


def _focus_first(form, name):
    """autofocus on `name` for a new form. A form sent back with mistakes has no autofocus: the
    page's error summary takes the focus instead (static/js/main.js)."""
    for field in form.fields.values():
        field.widget.attrs.pop("autofocus", None)
    if not form.is_bound:
        form.fields[name].widget.attrs["autofocus"] = True


class RulesUnderFirstPasswordMixin:
    """Password rule errors ("too short", "too common") under the first password box, beside
    the rules, instead of under the confirmation box where Django's forms put them."""

    first_password_field = "password1"

    def validate_password_for_user(self, user, password_field_name=None, **kwargs):
        return super().validate_password_for_user(user, self.first_password_field)


class RegisterForm(
    OneTakenEmailErrorMixin, RulesUnderFirstPasswordMixin, auth_forms.UserCreationForm
):
    """Email, first name, an optional mobile number and the password twice.

    UserCreationForm checks that the passwords match and runs AUTH_PASSWORD_VALIDATORS against
    the new user. An email that belongs to an account in any case is refused with EMAIL_TAKEN
    (RegisterView gives the same answer when two sign-ups for one email race each other).
    """

    email = AccountEmailField(
        help_text="You'll log in with this. We'll send order emails here too."
    )
    first_name = _name_field("First name", "given-name")
    phone = _mobile_field("We'll fill it in at checkout for delivery updates.")
    # Honeypot, as on the contact form: hidden from people, filled in by spam bots.
    website = copy.deepcopy(ContactForm.base_fields["website"])

    class Meta(auth_forms.UserCreationForm.Meta):
        model = UserModel
        fields = ("email", "first_name", "phone")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password1"].label = "Password"
        self.fields["password2"].label = "Confirm password"
        self.fields["password2"].help_text = ""
        _plain_password_help(self, "password1")
        _focus_first(self, "email")

    def clean_email(self):
        email = self.cleaned_data["email"]
        if email_taken(email):
            raise taken_error()
        return email

    @property
    def is_spam(self):
        return bool(self.cleaned_data.get("website"))


class ThrottledLoginMixin:
    """For AuthenticationForm subclasses: each submitted form counts one login attempt
    (accounts.throttle.check_login_attempt) before any field is cleaned. A refused attempt shows
    only the refusal and never reaches authenticate(): TOO_MANY_LOGINS for a rate limit (the
    same whether or not the account exists), the form's usual invalid-login message for an
    email longer than any account's."""

    def full_clean(self):
        if not self.is_bound or self.request is None:
            return super().full_clean()
        username = self.data.get("username")
        if isinstance(username, str) and len(username) > MAX_EMAIL_LENGTH:
            # Never echoed back into the page either.
            self.data = self.data.copy()
            self.data["username"] = ""
        verdict = check_login_attempt(self.request, username)
        if verdict is None:
            return super().full_clean()
        self._errors = ErrorDict(renderer=self.renderer)
        self.cleaned_data = {}
        if verdict == TOO_MANY:
            self.add_error(None, ValidationError(TOO_MANY_LOGINS, code=TOO_MANY))
        elif verdict == OVERLONG:
            self.add_error(None, self.get_invalid_login_error())


class LoginForm(ThrottledLoginMixin, auth_forms.AuthenticationForm):
    """Email and password. One message for a wrong password and an unknown email alike."""

    username = auth_forms.UsernameField(
        label="Email address",
        widget=forms.EmailInput(attrs={"spellcheck": "false", "autocapitalize": "none"}),
        error_messages={"required": "Please enter your email address."},
    )
    error_messages = {
        **auth_forms.AuthenticationForm.error_messages,
        "invalid_login": INVALID_LOGIN,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].error_messages["required"] = "Please enter your password."
        _focus_first(self, "username")


class AdminLoginForm(ThrottledLoginMixin, AdminAuthenticationForm):
    """The admin's login form (StoreAdminSite.login_form) with the shop's login limits, on the
    same counters: an account locked on one login page is locked on the other."""


class ProfileForm(forms.ModelForm):
    first_name = _name_field("First name", "given-name")
    last_name = _name_field("Last name", "family-name", required=False)
    phone = _mobile_field("We'll fill it in at checkout for delivery updates.")

    class Meta:
        model = UserModel
        fields = ("first_name", "last_name", "phone")


class AddressForm(forms.ModelForm):
    """A saved address, checked exactly like checkout's delivery details."""

    full_name = _checkout_field("full_name")
    phone = _checkout_field("phone")
    line1 = _checkout_field("line1")
    line2 = _checkout_field("line2")
    city = _checkout_field("city")
    state = _checkout_field("state")
    pincode = _checkout_field("pincode")
    is_default = forms.BooleanField(label="Make this my default address", required=False)

    class Meta:
        model = Address
        fields = ("full_name", "phone", "line1", "line2", "city", "pincode", "state", "is_default")


class PasswordResetForm(auth_forms.PasswordResetForm):
    email = AccountEmailField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _focus_first(self, "email")


class SetPasswordForm(RulesUnderFirstPasswordMixin, auth_forms.SetPasswordForm):
    first_password_field = "new_password1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].label = "New password"
        self.fields["new_password2"].label = "Confirm new password"
        self.fields["new_password2"].help_text = ""
        _plain_password_help(self, "new_password1")
        _focus_first(self, "new_password1")


class PasswordChangeForm(RulesUnderFirstPasswordMixin, auth_forms.PasswordChangeForm):
    first_password_field = "new_password1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "Current password"
        self.fields["new_password1"].label = "New password"
        self.fields["new_password2"].label = "Confirm new password"
        self.fields["new_password2"].help_text = ""
        _plain_password_help(self, "new_password1")
        # PasswordChangeForm puts autofocus on the current password; after mistakes the error
        # summary takes the focus instead.
        _focus_first(self, "old_password")


# ---------- The admin's user forms (accounts/admin.py) ----------


class AdminUserCreationForm(OneTakenEmailErrorMixin, auth_forms.AdminUserCreationForm):
    """ "Add user" in the admin: the same email rules as registration, one message per problem
    (the email field's own check comes first, so the model's unique checks on the email are
    skipped instead of repeating it)."""

    email = AccountEmailField()

    class Meta(auth_forms.AdminUserCreationForm.Meta):
        model = UserModel
        fields = ("email",)

    def clean_email(self):
        email = self.cleaned_data["email"]
        if email_taken(email):
            raise taken_error()
        return email


class AdminUserChangeForm(OneTakenEmailErrorMixin, auth_forms.UserChangeForm):
    email = AccountEmailField()

    class Meta(auth_forms.UserChangeForm.Meta):
        model = UserModel
        fields = "__all__"

    def clean_email(self):
        email = self.cleaned_data["email"]
        if email_taken(email, exclude_pk=self.instance.pk):
            raise taken_error()
        return email
