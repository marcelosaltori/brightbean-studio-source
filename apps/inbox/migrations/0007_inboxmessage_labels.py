from django.db import migrations, models


def _set_column_default(apps, schema_editor):
    # Same reason as 0003: the previous release keeps inserting messages
    # without this column while the new one is being rolled out.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("ALTER TABLE \"inbox_message\" ALTER COLUMN \"labels\" SET DEFAULT '[]'::jsonb")


def _drop_column_default(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute('ALTER TABLE "inbox_message" ALTER COLUMN "labels" DROP DEFAULT')


class Migration(migrations.Migration):
    dependencies = [
        ("inbox", "0006_inboxmessage_api_refreshed_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="inboxmessage",
            name="labels",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="inboxmessage",
            name="labels_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(_set_column_default, _drop_column_default),
    ]
