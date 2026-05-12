import os
from pathlib import Path

from django.core.management.base import BaseCommand

from sessions.services.sharepoint_browser import watch_uncompleted_sequence


class FileStopSignal:
    def __init__(self, path):
        self.path = Path(path)

    def is_set(self):
        return self.path.exists()


class Command(BaseCommand):
    help = "미완료 동영상을 visible 브라우저에서 연속으로 시청하고 완료 기록을 시도합니다."

    def add_arguments(self, parser):
        parser.add_argument("--max-wait-seconds", type=int, default=360 * 60)
        parser.add_argument("--stop-file", required=True)

    def handle(self, *args, **options):
        os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
        stop_signal = FileStopSignal(options["stop_file"])
        result = watch_uncompleted_sequence(
            max_wait_seconds=options["max_wait_seconds"],
            max_sessions=None,
            stop_event=stop_signal,
        )
        if result.failed:
            self.stdout.write(self.style.ERROR(f"연속 시청 실패: 완료 {result.completed}개, 실패 {result.failed}개"))
        elif result.stopped:
            self.stdout.write(self.style.WARNING(f"연속 시청 정지: 완료 {result.completed}개"))
        else:
            self.stdout.write(self.style.SUCCESS(f"연속 시청 완료: 완료 {result.completed}개"))
