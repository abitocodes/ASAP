from django.core.management.base import BaseCommand

from sessions.models import Session
from sessions.seed_data import INITIAL_SESSIONS


class Command(BaseCommand):
    help = "기본 세션 데이터를 SQLite 데이터베이스에 삽입합니다."

    def handle(self, *args, **options):
        created = 0
        existing = 0

        for name in INITIAL_SESSIONS:
            _, was_created = Session.objects.get_or_create(
                session_name=name,
                video_name=name,
                defaults={"status": Session.Status.PENDING},
            )
            if was_created:
                created += 1
            else:
                existing += 1

        self.stdout.write(self.style.SUCCESS(f"완료: 생성 {created}, 기존 {existing}"))
