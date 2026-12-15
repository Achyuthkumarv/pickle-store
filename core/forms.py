import re

from django import forms

from .models import ContactMessage

PHONE_RE = re.compile(r"[0-9+()\-\s]{7,15}")


class ContactForm(forms.ModelForm):
    # Honeypot: hidden from people, but spam bots fill it in. Not a model field, so never saved.
    website = forms.CharField(
        required=False,
        label="Leave this field empty",
        widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}),
    )

    class Meta:
        model = ContactMessage
        fields = ["name", "email", "phone", "message"]
        labels = {
            "name": "Your name",
            "email": "Email address",
            "phone": "Phone",
            "message": "How can we help?",
        }
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "message": forms.Textarea(attrs={"rows": 5}),
        }

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if phone and not PHONE_RE.fullmatch(phone):
            raise forms.ValidationError("Enter a valid phone number, for example 98765 43210.")
        return phone

    @property
    def is_spam(self):
        return bool(self.cleaned_data.get("website"))
