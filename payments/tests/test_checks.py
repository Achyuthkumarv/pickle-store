import pytest

from payments.checks import check_razorpay_settings


def test_no_warning_when_razorpay_is_configured():
    assert check_razorpay_settings(None) == []


@pytest.mark.parametrize(
    ("empty", "text"),
    [
        (
            ["RAZORPAY_WEBHOOK_SECRET"],
            "RAZORPAY_WEBHOOK_SECRET is not set: every Razorpay webhook is refused.",
        ),
        (
            ["RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"],
            "RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are not set: the pay page can't take "
            "payments.",
        ),
        (
            ["RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"],
            "RAZORPAY_KEY_SECRET is not set: the pay page can't take payments; "
            "RAZORPAY_WEBHOOK_SECRET is not set",
        ),
    ],
)
def test_missing_razorpay_settings_warn_on_deploy(settings, empty, text):
    for name in empty:
        setattr(settings, name, "")

    (warning,) = check_razorpay_settings(None)

    assert warning.id == "payments.W001" and text in warning.msg
