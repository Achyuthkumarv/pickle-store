"""Store every account email in lower case before 0004 makes the email unique whatever its case.

Up to Phase 5 only the domain was lowered ("Asha@example.com"). Two accounts whose emails differ
only in case can't both be kept: the migration stops with their addresses instead of choosing one,
so a person can merge them first (move the orders, delete the spare account) and migrate again.
Data only: https://docs.djangoproject.com/en/5.2/topics/migrations/#data-migrations
"""

from django.db import migrations
from django.db.models import Count
from django.db.models.functions import Lower


def lowercase_emails(apps, schema_editor):
    historical_user = apps.get_model("accounts", "User")  # the model as of this migration
    users = historical_user._default_manager.using(schema_editor.connection.alias)
    clashes = list(
        users.annotate(email_lower=Lower("email"))
        .values("email_lower")
        .annotate(accounts=Count("id"))
        .filter(accounts__gt=1)
        .values_list("email_lower", flat=True)
    )
    if clashes:
        raise RuntimeError(
            "These emails belong to more than one account when case is ignored: "
            f"{', '.join(sorted(clashes))}. Merge each pair into one account (move its orders, "
            "addresses and cart, then delete the other), then run migrate again."
        )
    # LOWER() in the database: the same function the unique constraint in 0004 uses.
    users.exclude(email=Lower("email")).update(email=Lower("email"))


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_address"),
    ]

    operations = [
        # Nothing to undo: lower-case emails are valid for the old schema too.
        migrations.RunPython(lowercase_emails, migrations.RunPython.noop),
    ]
