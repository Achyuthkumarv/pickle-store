"""Deployment check: online payment needs the three Razorpay settings.

Without the key id and secret the pay page can't start a payment, and without the webhook secret
every webhook is refused (so payments confirmed only by webhook would be missed). Runs with
`manage.py check --deploy`. System checks: https://docs.djangoproject.com/en/5.2/topics/checks/
"""

from django.conf import settings
from django.core.checks import Tags, Warning, register

KEYS = ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET")


@register(Tags.security, deploy=True)
def check_razorpay_settings(app_configs, **kwargs):
    problems = []
    missing = [name for name in KEYS if not getattr(settings, name, "")]
    if missing:
        verb = "is" if len(missing) == 1 else "are"
        problems.append(f"{' and '.join(missing)} {verb} not set: the pay page can't take payments")
    if not getattr(settings, "RAZORPAY_WEBHOOK_SECRET", ""):
        problems.append("RAZORPAY_WEBHOOK_SECRET is not set: every Razorpay webhook is refused")
    if not problems:
        return []
    return [
        Warning(
            "; ".join(problems) + ".",
            hint="Set the Razorpay keys and the webhook secret in the environment (.env).",
            id="payments.W001",
        )
    ]
