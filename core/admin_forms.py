"""Admin forms that save only what the person changed, and never over a change made meanwhile.

Django decides what changed by comparing the posted values with the row as it is when the form
is posted (ModelForm.changed_data), so a field that something else changed after the page was
opened (a sale took 3 jars, a webhook flagged the order) looks "changed", and the page's old value
is written back: 10 jars, a sale leaves 7, the owner edits another size's price, stock is 10
again. These forms carry the value each guarded field had when the page was drawn in a hidden
"<field>_seen" form field, rendered right after the field's input (SeenBoundField, through
Django 5.2's Field.bound_field_class), so it travels with the input on the change form, in
inlines and in list_editable rows:

- a guarded field counts as changed only when the posted value differs from the seen one;
- save() writes only the changed model fields (update_fields), so an untouched field is never
  written back;
- check_seen(current) compares the seen values with the row read under a lock (row_locked() in
  the same transaction as the save): a field the person changed that also changed in the
  database is refused with "Stock changed to 7 since you opened this page — please review." and
  the hidden value moves on to the new one, so saving again means "yes, use mine". Untouched
  fields that moved are shown with their new value if the page comes back with errors.

A post without the "_seen" values (a page from before this change) falls back to Django's own
comparison.
https://docs.djangoproject.com/en/5.2/ref/forms/api/#django.forms.Form.changed_data
https://docs.djangoproject.com/en/5.2/ref/forms/api/#django.forms.Form.bound_field_class
https://docs.djangoproject.com/en/5.2/ref/models/instances/#specifying-which-fields-to-save
"""

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.forms.boundfield import BoundField

from catalog.templatetags.money import rupee

SEEN = "_seen"
# Fields whose values are shown as rupees in the "changed since" message.
MONEY_FIELDS = {"price", "compare_at_price"}
_INVALID = object()  # a value the field can't read: never equal to anything


def render_seen(value):
    """The text a hidden input carries for a value (what HiddenInput renders: "" for None)."""
    return "" if value is None else str(value)


def _canonical(field, raw):
    """A posted or seen value as the field reads it, for comparisons: None and "" alike, line
    breaks as \\n; _INVALID when the field can't read it (the form reports that itself)."""
    try:
        value = field.to_python(raw)
    except ValidationError:
        return _INVALID
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    return value


def describe_value(field, name, value):
    """A value the way the person knows it: "7", "₹199", "ticked", "Tamil Nadu", "empty"."""
    if isinstance(field, forms.BooleanField):
        return "ticked" if value else "not ticked"
    if value in (None, ""):
        return "empty"
    if name in MONEY_FIELDS and isinstance(value, Decimal):
        return rupee(value)
    choices = dict(getattr(field, "choices", None) or ())
    return str(choices.get(value, value))


class SeenBoundField(BoundField):
    """Renders the field's widget followed by its hidden "<name>_seen" input."""

    def __str__(self):
        html = super().__str__()
        seen_name = self.name + SEEN
        if seen_name not in self.form.fields:
            return html
        return html + self.form[seen_name].as_widget()

    __html__ = __str__  # RenderableFieldMixin binds __html__ to its own __str__


def row_locked(model, pks):
    """{pk: row} for these rows, locked FOR UPDATE in pk order (the project's lock order), inside
    the caller's transaction (a savepoint here if there is one; the locks last until the outer
    transaction ends)."""
    pks = [pk for pk in pks if pk is not None]
    if not pks:
        return {}
    with transaction.atomic():
        rows = model._default_manager.select_for_update(of=("self",)).filter(pk__in=pks)
        return {row.pk: row for row in rows.order_by("pk")}


class SeenValuesMixin:
    """For a ModelForm: guards `seen_fields` (model field names in the form) on existing rows."""

    seen_fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.guarded = []
        if self.instance.pk is None:
            return  # a new row: nothing to compare with
        for name in self.seen_fields:
            field = self.fields.get(name)
            if field is None or field.disabled:
                continue
            self.guarded.append(name)
            field.bound_field_class = SeenBoundField
            self.fields[name + SEEN] = forms.CharField(
                required=False,
                strip=False,
                widget=forms.HiddenInput,
                initial=render_seen(self.get_initial_for_field(field, name)),
            )

    # ----- What the person changed -----

    def _seen_key(self, name):
        return self.add_prefix(name + SEEN)

    def seen_posted(self, name):
        return self.is_bound and self._seen_key(name) in self.data

    def _seen_raw(self, name):
        return self.data.get(self._seen_key(name))

    def changed_by_person(self, name):
        """True when the posted value of a guarded field differs from the value it had on the
        page."""
        field = self.fields[name]
        return _canonical(field, self[name].data) != _canonical(field, self._seen_raw(name))

    @property
    def changed_data(self):
        """Django's list for unguarded fields; the seen-value comparison for guarded ones (and
        never the hidden "_seen" fields themselves)."""
        django_changed = set(super().changed_data)
        seen_names = {name + SEEN for name in self.guarded}
        changed = []
        for name in self.fields:
            if name in seen_names:
                continue
            if name in self.guarded and self.seen_posted(name):
                if self.changed_by_person(name):
                    changed.append(name)
            elif name in django_changed:
                changed.append(name)
        return changed

    def changed_model_fields(self):
        """The changed fields that are columns of the row (what save() writes)."""
        columns = {
            field.name for field in self.instance._meta.concrete_fields if not field.primary_key
        }
        return [name for name in self.changed_data if name in columns]

    # ----- Changes made meanwhile -----

    def check_seen(self, current):
        """Compare the page's seen values with `current` (the row read under a lock)."""
        if current is None:
            return
        for name in self.guarded:
            if not self.seen_posted(name):
                continue
            field = self.fields[name]
            now = getattr(current, name)
            now_canonical = _canonical(field, render_seen(now))
            if now_canonical == _canonical(field, self._seen_raw(name)):
                continue  # nobody else changed it
            if name not in self.changed_data:
                self._show(name, now)  # untouched here: show today's value if the page returns
                continue
            if _canonical(field, self[name].data) == now_canonical:
                continue  # the person typed what is there now
            label = str(field.label or name.replace("_", " "))
            self.add_error(
                name,
                f"{label[:1].upper()}{label[1:]} changed to "
                f"{describe_value(field, name, now)} since you opened this page — please review.",
            )
            self._put(name + SEEN, render_seen(now))  # saving again keeps the typed value

    def lock_and_check(self):
        """check_seen() against this form's row, locked FOR UPDATE (for a form saved on its own;
        formsets lock all their rows at once, SeenValuesFormSetMixin)."""
        if self.guarded and self.instance.pk is not None:
            pk = self.instance.pk
            self.check_seen(row_locked(type(self.instance), [pk]).get(pk))

    def _writable_data(self):
        if not getattr(self, "_own_data", False):
            self.data = self.data.copy()  # never change request.POST or a caller's dict
            self._own_data = True
        return self.data

    def _put(self, name, text):
        self._writable_data()[self.add_prefix(name)] = text

    def _show(self, name, value):
        """Show `value` in the field (and as its seen value) when the form is displayed again."""
        data = self._writable_data()
        key = self.add_prefix(name)
        if isinstance(self.fields[name].widget, forms.CheckboxInput):
            if value:
                data[key] = "on"
            else:
                data.pop(key, None)
        else:
            data[key] = render_seen(value)
        self._put(name + SEEN, render_seen(value))

    # ----- Saving -----

    def save(self, commit=True):
        """An existing row saves only its changed model fields (a new one saves as usual)."""
        if not commit or self.instance._state.adding:
            return super().save(commit=commit)
        if self.errors:
            raise ValueError(
                f"The {self.instance._meta.object_name} could not be changed because the data "
                "didn't validate."
            )
        fields = self.changed_model_fields()
        if fields:
            self.instance.save(update_fields=fields)
        self._save_m2m()
        return self.instance


class SeenValuesFormSetMixin:
    """For model formsets (list_editable rows, inlines) whose forms use SeenValuesMixin: after
    the usual checks, the rows are locked and compared with what the page showed. Must run
    inside a transaction that also saves (the admin's change view is one; the list view is
    wrapped in one by the ModelAdmin)."""

    def clean(self):
        super().clean()
        forms_ = [
            form
            for form in self.initial_forms
            if getattr(form, "guarded", None) and form.instance.pk is not None
        ]
        current = row_locked(self.model, [form.instance.pk for form in forms_])
        for form in forms_:
            form.check_seen(current.get(form.instance.pk))


class CheckedSeenValuesMixin(SeenValuesMixin):
    """A form saved on its own (a change page, inside the admin's atomic change view): its row
    is locked and compared with the page in clean()."""

    def clean(self):
        cleaned_data = super().clean()
        self.lock_and_check()
        return cleaned_data
