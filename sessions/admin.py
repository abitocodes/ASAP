from django.contrib import admin

from .models import Session


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = (
        "session_name",
        "video_name",
        "status",
        "watch_started",
        "watch_completed",
        "sharepoint_modified_at",
        "last_watched_at",
        "completed_at",
    )
    list_filter = ("status", "watch_started", "watch_completed")
    search_fields = ("session_name", "video_name", "sharepoint_url")
    readonly_fields = ("created_at", "updated_at")
