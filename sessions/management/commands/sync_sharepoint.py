from django.conf import settings
from django.core.management.base import BaseCommand

from sessions.services.sharepoint_browser import sync_sharepoint_folder


class Command(BaseCommand):
    help = "visible Playwright 브라우저로 SharePoint 폴더의 동영상 파일을 동기화합니다."

    def add_arguments(self, parser):
        parser.add_argument("--url", default=settings.WATCH_TRACKER["DEFAULT_SHAREPOINT_URL"])
        parser.add_argument(
            "--wait-seconds",
            type=int,
            default=600,
            help="로그인과 SharePoint 목록 로드를 기다릴 최대 시간(초)",
        )

    def handle(self, *args, **options):
        result = sync_sharepoint_folder(options["url"], wait_seconds=options["wait_seconds"])
        self.stdout.write(self.style.SUCCESS(f"완료: 생성 {result.created}, 업데이트 {result.updated}"))
