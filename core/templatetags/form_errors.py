"""{{ form|error_links }}: (element id, message) for each field error of a form, for the error
summary at the top of a form that came back with mistakes (includes/error_summary.html, and the
checkout page). A radio group has no element of its own, so its link goes to the first radio.
"""

from django import forms, template

register = template.Library()


@register.filter
def error_links(form):
    links = []
    for field in form.visible_fields():
        is_radio = isinstance(field.field.widget, forms.RadioSelect)
        target = f"{field.auto_id}_0" if is_radio else field.auto_id
        links.extend((target, error) for error in field.errors)
    return links
