import pytest

from core.models import SiteConfig
from orders.forms import CheckoutForm, TrackOrderForm, clean_text, normalize_phone

from .factories import checkout_data

pytestmark = pytest.mark.django_db


def form_for(config, free=False, **fields):
    return CheckoutForm(checkout_data(payment_method="cod", **fields), config=config, free=free)


@pytest.mark.parametrize(
    "typed",
    [
        "9876543210",
        "98765 43210",
        "+91 98765-43210",
        "098765 43210",
        "+91-9876543210",
        "91 98765 43210",
        "(+91) 98765 43210",
        "98765.43210",
        " 98765 43210 ",
    ],
)
def test_phone_is_stored_as_ten_digits(config, typed):
    form = form_for(config, phone=typed)

    assert form.is_valid(), form.errors
    assert form.cleaned_data["phone"] == "9876543210"


@pytest.mark.parametrize(
    "typed",
    ["12345", "5876543210", "98765432101", "98765abc10", "+44 7700 900123", "0000000000"],
)
def test_other_phone_numbers_are_refused(config, typed):
    form = form_for(config, phone=typed)

    assert not form.is_valid()
    assert form.errors["phone"] == ["Enter a 10-digit mobile number, for example 98765 43210."]


def test_normalize_phone_leaves_text_it_can_not_read_alone():
    assert normalize_phone("call me") == "call me"
    assert normalize_phone("+91 98765 43210") == "9876543210"


@pytest.mark.parametrize("typed, stored", [("500034", "500034"), ("500 034", "500034")])
def test_pincode(config, typed, stored):
    form = form_for(config, pincode=typed)

    assert form.is_valid(), form.errors
    assert form.cleaned_data["pincode"] == stored


@pytest.mark.parametrize("typed", ["050034", "50003", "5000345", "ABCDEF", "50 00 3"])
def test_bad_pincodes_are_refused(config, typed):
    form = form_for(config, pincode=typed)

    assert not form.is_valid()
    assert form.errors["pincode"] == ["Enter a valid 6-digit PIN code."]


def test_state_must_be_one_of_the_list(config):
    assert form_for(config, state="TS").is_valid()
    unknown = form_for(config, state="XX")
    missing = form_for(config, state="")

    assert not unknown.is_valid() and not missing.is_valid()
    assert unknown.errors["state"] == ["Please choose your state from the list."]
    assert missing.errors["state"] == ["Please choose your state."]


def test_control_characters_are_stripped_from_every_text_field(config):
    form = form_for(
        config,
        full_name="Asha\x00  Rao\n",
        line1="Flat\t4B,\x0b Lotus",
        city="Hyder\x7fabad",
        customer_note="Ring\x00 the bell\r\nTwice  please\x1b",
        email=" ASHA.Rao\x00@Example.COM ",
    )

    assert form.is_valid(), form.errors
    data = form.cleaned_data
    assert data["full_name"] == "Asha Rao"
    assert data["line1"] == "Flat 4B, Lotus"
    assert data["city"] == "Hyderabad"
    assert data["customer_note"] == "Ring the bell\nTwice please"
    assert data["email"] == "asha.rao@example.com"


def test_clean_text():
    assert clean_text("a\x00b\u0085c  d") == "abc d"
    assert clean_text("one\r\ntwo\rthree", multiline=True) == "one\ntwo\nthree"


def test_required_fields_have_friendly_messages(config):
    form = CheckoutForm({}, config=config)

    assert not form.is_valid()
    assert form.errors["full_name"] == ["Please enter your full name."]
    assert form.errors["phone"] == ["Please enter your mobile number."]
    assert form.errors["pincode"] == ["Please enter your 6-digit PIN code."]
    assert form.errors["payment_method"] == ["Please choose how you'd like to pay."]
    assert "line2" not in form.errors and "customer_note" not in form.errors


def test_payment_choices_follow_the_cod_setting(config):
    assert [value for value, _ in form_for(config).fields["payment_method"].choices] == [
        "razorpay",
        "cod",
    ]
    config.cod_enabled = False
    config.save()
    config = SiteConfig.get()
    form = form_for(config)

    assert [value for value, _ in form.fields["payment_method"].choices] == ["razorpay"]
    assert not form.is_valid()
    assert form.errors["payment_method"] == [
        "Cash on Delivery is no longer available. Please choose another payment method."
    ]
    garbage = CheckoutForm(checkout_data(payment_method="cheque"), config=config)
    assert not garbage.is_valid()
    assert garbage.errors["payment_method"] == [
        "That payment method isn't available. Please choose another."
    ]


def test_no_payment_choice_when_nothing_is_due(config):
    form = CheckoutForm(checkout_data(), config=config, free=True)

    assert "payment_method" not in form.fields
    assert form.is_valid(), form.errors


@pytest.mark.parametrize(
    "typed, number",
    [("PKL-00012", "PKL-00012"), ("pkl-12", "PKL-00012"), (" PKL 00012 ", "PKL-00012")],
)
def test_track_form_reads_order_numbers_loosely(typed, number):
    form = TrackOrderForm({"number": typed, "phone": "+91 98765 43210"})

    assert form.is_valid(), form.errors
    assert form.cleaned_data == {"number": number, "phone": "9876543210"}


def test_track_form_refuses_other_text():
    form = TrackOrderForm({"number": "12", "phone": "9876543210"})

    assert not form.is_valid()
    assert form.errors["number"] == [
        "Enter the order number from your confirmation email, for example PKL-00001."
    ]


@pytest.mark.parametrize(
    "typed",
    ["९८७६५ ४३२१०", "９８７６５４３２１０", "+९१ ९८७६५-४३२१०", "٩٨٧٦٥٤٣٢١٠"],
)
def test_phone_digits_in_other_scripts_are_stored_as_ascii(config, typed):
    form = form_for(config, phone=typed)

    assert form.is_valid(), form.errors
    assert form.cleaned_data["phone"] == "9876543210"


@pytest.mark.parametrize("typed", ["५०००३४", "５０００３４"])
def test_pincode_digits_in_other_scripts_are_stored_as_ascii(config, typed):
    form = form_for(config, pincode=typed)

    assert form.is_valid(), form.errors
    assert form.cleaned_data["pincode"] == "500034"


def test_digit_lookalikes_are_not_digits(config):
    assert not form_for(config, phone="98765 4321²").is_valid()
    assert not form_for(config, pincode="①②③④⑤⑥").is_valid()
