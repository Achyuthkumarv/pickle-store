"""Merge a guest's cart into the customer's cart when they log in (PLAN.md: "merged on login").

user_logged_in is sent by django.contrib.auth.login() after it has cycled the session key; the
session data, including "cart_id", survives the cycle:
https://docs.djangoproject.com/en/5.2/ref/contrib/auth/#module-django.contrib.auth.signals
Connected in CartConfig.ready().
"""

import logging

from django.contrib.auth.signals import user_logged_in
from django.db import transaction
from django.dispatch import receiver

from .services import merge_guest_cart_on_login

logger = logging.getLogger(__name__)


@receiver(user_logged_in, dispatch_uid="cart.merge_guest_cart_on_login")
def merge_guest_cart(sender, request, user, **kwargs):
    session = getattr(request, "session", None)
    if session is None:
        return
    try:
        # The merge runs in its own transaction and any error is caught outside it: a failed merge
        # must never stop someone from logging in.
        with transaction.atomic():
            merge_guest_cart_on_login(session, user)
    except Exception:
        logger.exception("Could not merge the guest cart for user %s on login", user.pk)
