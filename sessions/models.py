from django.db import models
from django.utils import timezone


class Session(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "대기"
        WATCHING = "watching", "시청 중"
        COMPLETED = "completed", "완료"
        ERROR = "error", "오류"
        NOT_FOUND = "not_found", "파일 없음"

    session_name = models.CharField("세션 이름", max_length=500)
    video_name = models.CharField("동영상 이름", max_length=500, blank=True)

    watch_started = models.BooleanField("시청 시작 여부", default=False)
    watch_completed = models.BooleanField("시청 완료 여부", default=False)
    last_watched_at = models.DateTimeField("마지막 시청 시각", null=True, blank=True)
    completed_at = models.DateTimeField("시청 완료 시각", null=True, blank=True)
    completion_screenshot_path = models.CharField(
        "완료 시점 스크린샷 경로",
        max_length=1000,
        blank=True,
    )

    sharepoint_url = models.URLField("SharePoint URL", max_length=3000, blank=True)
    source_file_id = models.CharField("원본 파일 ID", max_length=500, blank=True)
    source_folder_url = models.URLField("원본 폴더 URL", max_length=3000, blank=True)
    sharepoint_modified_at = models.DateTimeField("SharePoint 수정 시각", null=True, blank=True)
    file_size = models.BigIntegerField("파일 크기", null=True, blank=True)
    duration_seconds = models.FloatField("동영상 길이(초)", null=True, blank=True)
    progress_seconds = models.FloatField("시청 진행률(초)", default=0)
    last_position_seconds = models.FloatField("마지막 재생 위치(초)", default=0)
    status = models.CharField(
        "상태",
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    synced_from_sharepoint_at = models.DateTimeField("SharePoint 동기화 시각", null=True, blank=True)
    automation_error = models.TextField("자동화 오류", blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-sharepoint_modified_at", "session_name", "video_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["session_name", "video_name"],
                name="unique_session_video",
            )
        ]

    def __str__(self):
        if self.video_name and self.video_name != self.session_name:
            return f"{self.session_name} - {self.video_name}"
        return self.session_name

    def mark_started(self):
        self.watch_started = True
        self.status = self.Status.WATCHING
        self.last_watched_at = timezone.now()
        self.save(update_fields=["watch_started", "status", "last_watched_at", "updated_at"])

    def mark_completed(self, screenshot_path, duration_seconds=None, position_seconds=None):
        now = timezone.now()
        self.watch_started = True
        self.watch_completed = True
        self.status = self.Status.COMPLETED
        self.automation_error = ""
        self.last_watched_at = now
        self.completed_at = now
        self.completion_screenshot_path = screenshot_path
        if duration_seconds is not None:
            self.duration_seconds = duration_seconds
        if position_seconds is not None:
            self.progress_seconds = position_seconds
            self.last_position_seconds = position_seconds
        self.save()
