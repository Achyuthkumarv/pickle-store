"""Input checks for the cart's POST actions. The pages render plain HTML forms; these classes only
parse and validate what comes back (never trusted: the size, stock and quantity are re-checked in
services). https://docs.djangoproject.com/en/5.2/ref/forms/fields/
"""

from django import forms


class AddToCartForm(forms.Form):
    variant_id = forms.IntegerField(min_value=1)
    quantity = forms.IntegerField(min_value=1)
    buy_now = forms.BooleanField(required=False)


class QuantityForm(forms.Form):
    quantity = forms.IntegerField(min_value=0)  # 0 removes the line


class CouponForm(forms.Form):
    code = forms.CharField(max_length=30)
