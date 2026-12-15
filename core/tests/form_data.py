"""Rebuild what an admin page would post back unchanged, from the GET response's forms (the
hidden "_seen" values included, as a browser sends them). Not collected by pytest."""

from django.forms import CheckboxInput


def _put(data, key, field, value):
    if isinstance(field.widget, CheckboxInput):
        if value:
            data[key] = "on"
        return
    if value is None:
        value = ""
    if isinstance(value, (list, tuple)):
        data[key] = [str(item) for item in value]
    else:
        data[key] = str(value)


def form_data(form):
    data = {}
    for name, field in form.fields.items():
        _put(data, form.add_prefix(name), field, form[name].value())
    return data


def formset_data(formset):
    data = {
        f"{formset.prefix}-{name}": str(formset.management_form[name].value())
        for name in formset.management_form.fields
    }
    for form in formset.forms:
        data.update(form_data(form))
    return data


def change_page_data(response):
    """The change form and every inline formset of an admin change page."""
    data = form_data(response.context["adminform"].form)
    for inline in response.context["inline_admin_formsets"]:
        data.update(formset_data(inline.formset))
    return data


def changelist_data(response):
    """The list_editable rows of a changelist page, plus the Save button."""
    return {**formset_data(response.context["cl"].formset), "_save": "Save"}


def row_prefix(formset, pk):
    """The prefix ("form-3") of the row for this pk."""
    return next(form.prefix for form in formset.forms if form.instance.pk == pk)
