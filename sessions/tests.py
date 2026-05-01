from datetime import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sessions.models import Session
from sessions.seed_data import INITIAL_SESSIONS
from sessions.services.sharepoint_browser import (
    _child_sharepoint_url,
    _entries_to_files_and_folders,
    _matching_known_session_name,
    _normalize_text,
    _parse_sharepoint_modified_at,
)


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


class SharePointEntryExtractionTests(TestCase):
    def test_unknown_folder_is_traversal_candidate(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "New Seminar Folder",
                    "href": "https://example.sharepoint.com/personal/user/_layouts/15/onedrive.aspx?id=/folder",
                    "rowText": "New Seminar Folder Modified October 6, 2025",
                    "modifiedText": "Modified October 6, 2025",
                }
            ],
            known_session_names={},
            current_folder_url="https://example.sharepoint.com/root",
            parent_name="",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(files, [])
        self.assertEqual(len(folders), 1)
        self.assertEqual(folders[0].name, "New Seminar Folder")

    def test_unknown_folder_without_href_gets_child_url_from_parent_id(self):
        parent_url = "https://example.sharepoint.com/personal/user/_layouts/15/onedrive.aspx?id=%2Fpersonal%2Fuser%2FDocuments%2FRecordings&viewid=abc"

        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "From theory to praxis - Developing a unique business idea",
                    "href": "",
                    "rowText": "From theory to praxis - Developing a unique business idea\\n2025년 12월 1일\\n2개 항목",
                    "modifiedText": "2025년 12월 1일",
                }
            ],
            known_session_names={},
            current_folder_url=parent_url,
            parent_name="",
            root_url=parent_url,
        )

        self.assertEqual(files, [])
        self.assertEqual(len(folders), 1)
        self.assertIn("From%20theory%20to%20praxis", folders[0].url)

    def test_video_inside_unknown_folder_keeps_parent_session_name(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "recording.mp4",
                    "href": "https://example.sharepoint.com/personal/user/recording.mp4",
                    "rowText": "recording.mp4 Modified October 6, 2025",
                    "modifiedText": "Modified October 6, 2025",
                }
            ],
            known_session_names={},
            current_folder_url="https://example.sharepoint.com/folder",
            parent_name="New Seminar Folder",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(folders, [])
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, "recording.mp4")
        self.assertEqual(files[0].parent_name, "New Seminar Folder")

    def test_child_sharepoint_url_extends_onedrive_id(self):
        parent_url = "https://example.sharepoint.com/personal/user/_layouts/15/onedrive.aspx?id=%2Fpersonal%2Fuser%2FDocuments%2FRecordings&viewid=abc"

        child_url = _child_sharepoint_url(parent_url, "Part 1")

        self.assertIn("Part%201", child_url)
        self.assertIn("viewid=abc", child_url)

    def test_nested_folder_keeps_top_level_session_name(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "Part 1",
                    "href": "https://example.sharepoint.com/personal/user/part-1",
                    "rowText": "Part 1 Modified October 6, 2025",
                    "modifiedText": "Modified October 6, 2025",
                }
            ],
            known_session_names={},
            current_folder_url="https://example.sharepoint.com/folder",
            parent_name="From theory to praxis - Developing a unique business idea",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(files, [])
        self.assertEqual(len(folders), 1)
        self.assertEqual(folders[0].session_name, "From theory to praxis - Developing a unique business idea")
