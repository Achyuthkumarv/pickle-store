from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from cart.models import Cart, CartItem

from .factories import make_cart

pytestmark = pytest.mark.django_db


def test_days_0_deletes_every_guest_cart_and_keeps_customers_carts(django_user_model, small):
    customer = django_user_model.objects.create_user("asha@example.com", "pw")
    make_cart(lines=[(small, 1)])
    make_cart()
    kept = make_cart(user=customer, lines=[(small, 2)])
    out = StringIO()

    call_command("purge_carts", "--days", "0", stdout=out)

    assert list(Cart.objects.all()) == [kept]
    assert CartItem.objects.get().cart == kept
    assert out.getvalue().strip() == "Deleted 2 guest carts."


def test_default_keeps_guest_carts_used_in_the_last_30_days(small):
    old = make_cart(lines=[(small, 1)])
    fresh = make_cart(lines=[(small, 1)])
    Cart.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(days=31))
    out = StringIO()

    call_command("purge_carts", stdout=out)

    assert list(Cart.objects.all()) == [fresh]
    assert out.getvalue().strip() == "Deleted 1 guest cart unchanged for 30 days or more."


def test_negative_days_are_refused():
    with pytest.raises(CommandError):
        call_command("purge_carts", "--days", "-1")
