from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("watch_sessions", "0002_remove_xlsx_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="session",
            name="sharepoint_modified_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="SharePoint 수정 시각"),
        ),
        migrations.AlterModelOptions(
            name="session",
            options={"ordering": ["-sharepoint_modified_at", "session_name", "video_name"]},
        ),
    ]
