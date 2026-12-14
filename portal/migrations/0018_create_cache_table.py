from django.core.management import call_command
from django.db import migrations


def create_cache_table(apps, schema_editor):
    # Table for settings.CACHES (failed sign-in counters). Safe to run again.
    call_command("createcachetable", database=schema_editor.connection.alias, verbosity=0)


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0017_invoice_checks_and_renewal_reminders"),
    ]

    operations = [
        migrations.RunPython(create_cache_table, migrations.RunPython.noop),
    ]
