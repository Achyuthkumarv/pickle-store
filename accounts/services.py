"""Address book rules shared by the account pages and checkout.

A customer with saved addresses always has exactly one default one: the first address they save
becomes the default, Address.save() moves the default when another one is chosen, and deleting the
default hands it to their newest remaining address.
"""

from django.db import transaction

from .models import Address


def remember_address(user, data):
    """Keep the address a customer just ordered to (checkout's "Save this address to my account").

    data: CheckoutForm.cleaned_data, so every value is already cleaned and validated. Nothing is
    added when the same address is in their book already. Returns the Address.
    """
    fields = {name: data.get(name) or "" for name in Address.CHECKOUT_FIELDS}
    with transaction.atomic():
        existing = Address.objects.filter(user=user, **fields).first()
        if existing is not None:
            return existing
        first = not Address.objects.filter(user=user).exists()
        return Address.objects.create(user=user, is_default=first, **fields)


def make_default(address):
    """Make this the customer's default address (Address.save() clears the old default)."""
    address.is_default = True
    address.save(update_fields=["is_default"])
    return address


def delete_address(address):
    """Delete an address. When it was the default, the newest remaining address takes over."""
    with transaction.atomic():
        user_id, was_default = address.user_id, address.is_default
        address.delete()
        if was_default:
            newest = Address.objects.filter(user_id=user_id).order_by("-pk").first()
            if newest is not None:
                make_default(newest)
