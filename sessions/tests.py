from datetime import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sessions.models import Session
from sessions.seed_data import INITIAL_SESSIONS
from sessions.services.sharepoint_browser import _matching_known_session_name, _parse_sharepoint_modified_at, _normalize_text


class DashboardTests(TestCase):
    def test_dashboard_renders_sessions(self):
        Session.objects.create(session_name="Session A", video_name="Video A.mp4")

        response = self.client.get(reverse("sessions:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Session A")
        self.assertContains(response, "SQLite 데이터베이스의 시청 상태")

    def test_dashboard_orders_sessions_by_sharepoint_modified_at_desc(self):
        older = Session.objects.create(
            session_name="Older",
            video_name="Older.mp4",
            sharepoint_modified_at=timezone.make_aware(datetime(2025, 1, 1)),
        )
        newer = Session.objects.create(
            session_name="Newer",
            video_name="Newer.mp4",
            sharepoint_modified_at=timezone.make_aware(datetime(2025, 10, 6)),
        )

        response = self.client.get(reverse("sessions:dashboard"))

        sessions = list(response.context["sessions"])
        self.assertLess(sessions.index(newer), sessions.index(older))


class InitialSessionDataTests(TestCase):
    def test_initial_session_names_are_available_for_seed_command(self):
        self.assertEqual(len(INITIAL_SESSIONS), 23)
        self.assertIn("02 April - Launch", INITIAL_SESSIONS)


class SharePointDateParseTests(TestCase):
    def test_parse_sharepoint_modified_date_from_row_text(self):
        parsed = _parse_sharepoint_modified_at("Modified October 6, 2025 3:45 PM by user")

        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.year, 2025)
        self.assertEqual(parsed.month, 10)
        self.assertEqual(parsed.day, 6)

    def test_match_session_name_with_apostrophe_variants(self):
        session_name = "The Development and Presentation of your Master's Dissertation and Doctoral Thesis"
        known_names = {_normalize_text(session_name): session_name}

        matched = _matching_known_session_name(
            "The Development and Presentation of your Masters Dissertation and Doctoral Thesis",
            known_names,
        )

        self.assertEqual(matched, session_name)
