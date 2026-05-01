from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("watch_sessions", "0001_initial"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="session",
            name="imported_from_xlsx_at",
        ),
        migrations.RemoveField(
            model_name="session",
            name="xlsx_row_number",
        ),
    ]
