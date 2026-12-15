"""{{ data|ld_json }}: a <script type="application/ld+json"> element with `data` as JSON, for
schema.org structured data (catalog/seo.py builds it).

Django's json_script filter does the same escaping but always writes type="application/json",
which search engines ignore; this uses its escapes (<, > and & as \\u003C, \\u003E, \\u0026), so
no value, a product name included, can close the element or open a comment.
https://docs.djangoproject.com/en/5.2/ref/templates/builtins/#json-script
"""

import json

from django import template
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.safestring import mark_safe

register = template.Library()

_SCRIPT_ESCAPES = {ord(">"): "\\u003E", ord("<"): "\\u003C", ord("&"): "\\u0026"}


@register.filter
def ld_json(data):
    text = json.dumps(data, cls=DjangoJSONEncoder, ensure_ascii=False).translate(_SCRIPT_ESCAPES)
    return mark_safe(f'<script type="application/ld+json">{text}</script>')  # noqa: S308
