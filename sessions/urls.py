from django.urls import path

from . import views


app_name = "sessions"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("sync-sharepoint/", views.sync_sharepoint, name="sync_sharepoint"),
    path("watch-next/", views.watch_next, name="watch_next"),
    path("watch/<int:pk>/", views.watch_one, name="watch_one"),
    path("not-found/<int:pk>/", views.mark_not_found, name="mark_not_found"),
    path("api/status/", views.status_api, name="status_api"),
]
