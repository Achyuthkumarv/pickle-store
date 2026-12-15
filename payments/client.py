"""The Razorpay SDK client and the only conversions between rupees and paise.

Razorpay amounts are integers in paise ("the smallest currency sub-unit"):
https://razorpay.com/docs/api/orders/create/ . Rupees become paise only in to_paise() and paise
become rupees only in from_paise(); money is always Decimal, never float.

Client: https://github.com/razorpay/razorpay-python (README; razorpay/client.py in 2.0.1). The SDK
sends every request through the requests.Session it is given (`Client(session=None, auth=None)`)
and sets no timeout, and "by default, requests do not time out unless a timeout value is set
explicitly", so get_client() hands it a session with a default (connect, read) timeout: a stalled
connection can't hang a page, or hold an order's row lock, for long. The connect timeout is
"slightly larger than a multiple of 3", as the requests docs advise.
https://requests.readthedocs.io/en/latest/user/advanced/#timeouts
"""

from decimal import ROUND_HALF_UP, Decimal

import razorpay
import requests
from django.conf import settings

# (connect, read) seconds for each call to the Razorpay API.
TIMEOUT = (6.05, 15)


class _TimeoutSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", TIMEOUT)
        return super().request(method, url, **kwargs)


def get_client() -> razorpay.Client:
    return razorpay.Client(
        session=_TimeoutSession(),
        auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
    )


def to_paise(amount: Decimal) -> int:
    """Rupees (Decimal, int or str) as whole paise, rounding half a paisa up: 199.50 -> 19950."""
    if isinstance(amount, float):
        raise TypeError("Money is a Decimal, never a float.")
    return int((Decimal(amount) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paise(paise) -> Decimal:
    """Whole paise from Razorpay (an int) as rupees: 19950 -> Decimal("199.50")."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError(f"Razorpay amounts are whole paise, not {paise!r}.")
    return (Decimal(paise) / 100).quantize(Decimal("0.01"))
