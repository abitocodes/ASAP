from django.core.management.base import BaseCommand

from sessions.services.sharepoint_browser import watch_next_uncompleted


class Command(BaseCommand):
    help = "다음 미완료 동영상을 visible 브라우저에서 열고 자동 완료 기록을 시도합니다."

    def add_arguments(self, parser):
        parser.add_argument("--max-wait-minutes", type=int, default=360)

    def handle(self, *args, **options):
        result = watch_next_uncompleted(max_wait_seconds=options["max_wait_minutes"] * 60)
        if result is None:
            self.stdout.write(self.style.WARNING("시청할 미완료 동영상이 없습니다."))
        elif result.completed:
            self.stdout.write(self.style.SUCCESS(f"완료: 세션 ID {result.session_id}, {result.screenshot_path}"))
        else:
            self.stdout.write(self.style.ERROR(f"실패: 세션 ID {result.session_id}, {result.error}"))
