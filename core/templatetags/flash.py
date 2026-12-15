"""Flash message helpers for base.html: {% load flash %}.

Views steer how a message is shown with extra tags
(https://docs.djangoproject.com/en/5.2/ref/contrib/messages/#adding-extra-message-tags):
"view-cart" adds a link to the cart, and "at-<element id>" asks for the message to be shown inside
that element (a cart line or a product card the redirect scrolled to), which static/js/main.js
does once the page has loaded. Without JavaScript every message stays at the top of the page.
"""

from django import template

register = template.Library()

TARGET_PREFIX = "at-"


def _extra_tags(message):
    return (getattr(message, "extra_tags", "") or "").split()


@register.filter
def has_message_tag(message, tag):
    """{% if message|has_message_tag:"view-cart" %}: an exact tag, not a substring."""
    return tag in _extra_tags(message)


@register.filter
def message_target(message):
    """The id of the element the message belongs in ("line-12" for "at-line-12"), or ""."""
    for tag in _extra_tags(message):
        if tag.startswith(TARGET_PREFIX) and len(tag) > len(TARGET_PREFIX):
            return tag[len(TARGET_PREFIX) :]
    return ""
