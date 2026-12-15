"""Checkout and order tracking forms.

Every text field drops control characters (NUL included, which PostgreSQL can't store) before
validation; single-line fields also collapse runs of whitespace. Phone numbers are stored as the
10 digits of an Indian mobile number, however they were typed. Validators:
https://docs.djangoproject.com/en/5.2/ref/validators/#regexvalidator
Fields: https://docs.djangoproject.com/en/5.2/ref/forms/fields/
"""

import re
import unicodedata

from django import forms
from django.core.validators import RegexValidator

from .constants import INDIAN_STATES
from .models import PaymentMethod
from .services import offered_payment_methods


def whatsapp_updates_offered(config):
    from notifications.services import is_enabled  # notifications depends on orders

    return is_enabled(config)


# ASCII digits only: \d would also accept Devanagari or fullwidth digits, which ascii_digits()
# converts first so they are stored the way couriers and /track/ expect.
MOBILE_RE = r"^[6-9][0-9]{9}$"
PINCODE_RE = r"^[1-9][0-9]{5}$"
ORDER_NUMBER = re.compile(r"PKL-?([0-9]{1,10})")
COD_UNAVAILABLE = "Cash on Delivery is no longer available. Please choose another payment method."
# The address_id choice of a signed-in customer who types in an address instead of a saved one.
NEW_ADDRESS = "new"

# Tabs and line breaks (0x09-0x0D) become spaces in single-line fields; every other control
# character, NUL included, is removed. Used with str.translate().
_CONTROL = {code: None for code in [*range(0x20), *range(0x7F, 0xA0)]}
_SINGLE_LINE = {**_CONTROL, **{code: " " for code in range(0x09, 0x0E)}}
_MULTI_LINE = {**_CONTROL, 0x0A: "\n", 0x09: " "}


def clean_text(value, multiline=False):
    """Text as people meant it: no control characters; single lines with whitespace collapsed."""
    if multiline:
        lines = str(value).replace("\r\n", "\n").replace("\r", "\n").translate(_MULTI_LINE)
        return "\n".join(" ".join(line.split()) for line in lines.split("\n")).strip()
    return " ".join(str(value).translate(_SINGLE_LINE).split())


def ascii_digits(value):
    """Any Unicode decimal digit as its ASCII digit: "९८७" and "９８７" -> "987".

    unicodedata.decimal() only knows real decimal digits (category Nd), so superscripts or
    circled numbers are left alone. https://docs.python.org/3/library/unicodedata.html
    """
    return "".join(
        str(digit) if (digit := unicodedata.decimal(char, None)) is not None else char
        for char in str(value)
    )


def normalize_phone(value):
    """ "98765 43210", "+91 98765-43210", "098765 43210" -> "9876543210".

    Only digits, spaces, dots, hyphens, brackets and one + before the digits are accepted; a
    leading 91 (12 digits) or 0 (11 digits) is dropped. Anything else comes back unchanged, so the
    mobile number validator rejects it.
    """
    text = ascii_digits(clean_text(value))
    if not re.fullmatch(r"\(?\+?[0-9\s().-]+", text):
        return text
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


def normalize_order_number(value):
    """ "pkl-12", "PKL00012", " PKL-00012 " -> "PKL-00012"; anything else unchanged."""
    text = "".join(ascii_digits(clean_text(value)).split()).upper()
    match = ORDER_NUMBER.fullmatch(text)
    return f"PKL-{int(match.group(1)):05d}" if match else text


class TextField(forms.CharField):
    def __init__(self, *, multiline=False, **kwargs):
        self.multiline = multiline
        super().__init__(**kwargs)

    def to_python(self, value):
        if value not in self.empty_values:
            value = clean_text(value, multiline=self.multiline)
        return super().to_python(value)


class LowercaseEmailField(forms.EmailField):
    def to_python(self, value):
        if value not in self.empty_values:
            value = clean_text(value)
        return super().to_python(value).lower()


class MobileNumberField(forms.CharField):
    default_validators = [
        RegexValidator(MOBILE_RE, "Enter a 10-digit mobile number, for example 98765 43210.")
    ]

    def to_python(self, value):
        value = super().to_python(value)
        return normalize_phone(value) if value else value


class PincodeField(forms.CharField):
    default_validators = [RegexValidator(PINCODE_RE, "Enter a valid 6-digit PIN code.")]

    def to_python(self, value):
        value = super().to_python(value)
        return "".join(ascii_digits(clean_text(value)).split()) if value else value


def _input(autocomplete, **attrs):
    return forms.TextInput(attrs={"autocomplete": autocomplete, **attrs})


class CheckoutForm(forms.Form):
    """Contact details, the delivery address and the payment method.

    Payment choices come from SiteConfig: online payment always, Cash on Delivery when enabled.
    With nothing to pay (free=True) the field is left out. The page also posts a
    checkout_key_<method> for each method; the view hands the chosen one to
    orders.services.create_order_from_cart().

    Signed-in customers (addresses = their saved accounts.Address rows, possibly none) also get
    save_address ("Save this address to my account", ticked when they have no addresses yet)
    and, once they have addresses, address_id: one radio per saved address plus NEW_ADDRESS.
    """

    full_name = TextField(
        label="Full name",
        max_length=100,
        widget=_input("name"),
        error_messages={"required": "Please enter your full name."},
    )
    email = LowercaseEmailField(
        label="Email address",
        max_length=254,
        help_text="We'll send your order confirmation here.",
        widget=forms.EmailInput(attrs={"autocomplete": "email", "spellcheck": "false"}),
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address, for example name@example.com.",
        },
    )
    phone = MobileNumberField(
        label="Mobile number",
        max_length=20,
        help_text="For delivery updates from the courier.",
        widget=forms.TextInput(
            attrs={"autocomplete": "tel-national", "inputmode": "tel", "type": "tel"}
        ),
        error_messages={"required": "Please enter your mobile number."},
    )
    line1 = TextField(
        label="Flat, house no., building",
        max_length=200,
        widget=_input("address-line1"),
        error_messages={"required": "Please enter your flat, house number or building."},
    )
    line2 = TextField(
        label="Area, street, landmark",
        max_length=200,
        required=False,
        widget=_input("address-line2"),
    )
    city = TextField(
        label="Town / city",
        max_length=100,
        widget=_input("address-level2"),
        error_messages={"required": "Please enter your town or city."},
    )
    state = forms.ChoiceField(
        label="State",
        choices=[("", "Select your state")] + INDIAN_STATES,
        widget=forms.Select(attrs={"autocomplete": "address-level1"}),
        error_messages={
            "required": "Please choose your state.",
            "invalid_choice": "Please choose your state from the list.",
        },
    )
    pincode = PincodeField(
        label="PIN code",
        max_length=10,
        widget=_input("postal-code", inputmode="numeric"),
        error_messages={"required": "Please enter your 6-digit PIN code."},
    )
    customer_note = TextField(
        label="Delivery instructions",
        multiline=True,
        max_length=500,
        required=False,
        help_text="Anything the courier should know, like a landmark or a good time to call.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    payment_method = forms.ChoiceField(
        label="Payment method",
        widget=forms.RadioSelect,
        error_messages={
            "required": "Please choose how you'd like to pay.",
            "invalid_choice": "That payment method isn't available. Please choose another.",
        },
    )

    # Order updates on WhatsApp (notifications app), offered only when the store has them switched
    # on and connected (__init__ removes the box otherwise). Unticked by default: WhatsApp's rules
    # and India's data protection law both want a clear yes from the customer.
    whatsapp_updates = forms.BooleanField(
        required=False,
        label="Send me order updates on WhatsApp",
        help_text="Confirmation, shipping and any changes, on the mobile number above. "
        "You'll get them by email either way.",
    )

    def __init__(self, data=None, *args, config, free=False, addresses=None, **kwargs):
        # A saved address chosen on the page (address_id) replaces whatever was posted for the
        # name, mobile number and address, before any validation: those values are then checked
        # like typed-in ones. An id that isn't one of this customer's addresses matches nothing
        # here and is refused below as an invalid choice (addresses are scoped to the customer).
        self.addresses = addresses
        self.saved_address = None
        if addresses and data is not None:
            chosen = str(data.get("address_id", ""))
            self.saved_address = next((a for a in addresses if str(a.pk) == chosen), None)
            if self.saved_address is not None:
                data = data.copy()  # QueryDict.copy() is mutable; a plain dict copies too
                for name, value in self.saved_address.checkout_data().items():
                    data[name] = value
        super().__init__(data, *args, **kwargs)
        if not whatsapp_updates_offered(config):
            del self.fields["whatsapp_updates"]
        if addresses is not None:
            self._add_address_book_fields(addresses)
        if free:
            del self.fields["payment_method"]
            return
        field = self.fields["payment_method"]
        methods = offered_payment_methods(config)
        field.choices = [(method.value, method.label) for method in methods]
        field.initial = methods[0].value
        if (
            self.data.get("payment_method") == PaymentMethod.COD
            and PaymentMethod.COD not in methods
        ):
            # Switched off while the customer had the page open.
            field.error_messages = {**field.error_messages, "invalid_choice": COD_UNAVAILABLE}

    def _add_address_book_fields(self, addresses):
        if addresses:
            self.fields["address_id"] = forms.ChoiceField(
                label="Deliver to",
                required=False,  # nothing chosen counts as a new address
                choices=[(str(address.pk), str(address)) for address in addresses]
                + [(NEW_ADDRESS, "A new address")],
                widget=forms.RadioSelect,
                error_messages={
                    "invalid_choice": "Please choose one of your saved addresses or a new address."
                },
            )
        self.fields["save_address"] = forms.BooleanField(
            label="Save this address to my account",
            required=False,
            initial=not addresses,
        )
        # The address choice comes before the address fields (the error summary follows this).
        self.order_fields(["full_name", "email", "phone", "address_id"])

    @property
    def remember_address(self):
        """True when the customer typed in an address and asked to keep it (after is_valid())."""
        return self.saved_address is None and bool(self.cleaned_data.get("save_address"))


class TrackOrderForm(forms.Form):
    number = forms.CharField(
        label="Order number",
        max_length=30,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autocapitalize": "characters",
                "spellcheck": "false",
                "placeholder": "PKL-00001",
            }
        ),
        error_messages={"required": "Please enter your order number."},
    )
    phone = MobileNumberField(
        label="Mobile number used for the order",
        max_length=20,
        widget=forms.TextInput(
            attrs={"autocomplete": "tel-national", "inputmode": "tel", "type": "tel"}
        ),
        error_messages={"required": "Please enter your mobile number."},
    )

    def clean_number(self):
        number = normalize_order_number(self.cleaned_data["number"])
        if not ORDER_NUMBER.fullmatch(number):
            raise forms.ValidationError(
                "Enter the order number from your confirmation email, for example PKL-00001."
            )
        return number
