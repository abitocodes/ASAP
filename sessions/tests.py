from datetime import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sessions.models import Session
from sessions.seed_data import INITIAL_SESSIONS
from sessions.services.sharepoint_browser import (
    SharePointFile,
    _child_sharepoint_url,
    _entries_to_files_and_folders,
    _matching_known_session_name,
    _next_uncompleted_session,
    _normalize_text,
    _parse_sharepoint_modified_at,
    _resume_position_seconds,
    _save_current_media_progress,
    _seek_to_resume_position,
    sync_sharepoint_folder,
)


class DashboardTests(TestCase):
    def test_dashboard_renders_sessions(self):
        Session.objects.create(session_name="Session A", video_name="Video A.mp4")

        response = self.client.get(reverse("sessions:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Session A")
        self.assertContains(response, "SQLite 데이터베이스의 시청 상태")

    def test_dashboard_uses_single_line_name_truncation_and_formats_modified_date(self):
        Session.objects.create(
            session_name="A very long session name that should be truncated in the table",
            video_name="A very long video name that should also be truncated.mp4",
            sharepoint_modified_at=timezone.make_aware(datetime(2026, 12, 1, 15, 30)),
        )

        response = self.client.get(reverse("sessions:dashboard"))

        self.assertContains(response, "수정일")
        self.assertContains(response, "26-12-01")
        self.assertNotContains(response, "2026년")
        self.assertContains(response, "text-ellipsis")
        self.assertContains(response, "A very long session name that should be truncated in the table")
        self.assertContains(response, "A very long video name that should also be truncated.mp4")

    def test_dashboard_uses_settings_dialogs_for_action_forms(self):
        response = self.client.get(reverse("sessions:dashboard"))

        self.assertContains(response, 'id="sync-settings"')
        self.assertContains(response, 'id="watch-settings"')
        self.assertContains(response, "동영상 목록 동기화")
        self.assertContains(response, "연속 시청 시작")
        self.assertContains(response, "SharePoint 폴더 URL")
        self.assertContains(response, "로그인 대기 시간(분)")
        self.assertContains(response, "동영상당 최대 대기 시간(분)")

    def test_dashboard_shows_disabled_completed_action_for_completed_session(self):
        Session.objects.create(
            session_name="Completed Session",
            video_name="Completed Video.mp4",
            watch_started=True,
            watch_completed=True,
            status=Session.Status.COMPLETED,
            completion_screenshot_path="watch_screenshots/completed.png",
        )

        response = self.client.get(reverse("sessions:dashboard"))

        self.assertContains(response, "보기")
        self.assertContains(response, 'id="screenshot-')
        self.assertContains(response, '<dialog id="screenshot-', html=False)
        self.assertContains(response, 'data-src="/media/watch_screenshots/completed.png"')
        self.assertNotContains(response, ' src="/media/watch_screenshots/completed.png"')
        self.assertNotContains(response, 'target="_blank"')
        self.assertContains(response, "disabled>완료</button>", html=False)
        self.assertNotContains(response, "파일 없음")

    def test_dashboard_shows_watch_action_for_pending_session(self):
        Session.objects.create(session_name="Pending Session", video_name="Pending Video.mp4")

        response = self.client.get(reverse("sessions:dashboard"))

        self.assertContains(response, "시청")
        self.assertNotContains(response, "파일 없음")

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


class SessionModelTests(TestCase):
    def test_mark_completed_clears_previous_automation_error(self):
        session = Session.objects.create(
            session_name="Recovered Session",
            video_name="Recovered Video.mp4",
            status=Session.Status.ERROR,
            automation_error="이전 자동화 오류",
        )

        session.mark_completed("watch_screenshots/recovered.png", duration_seconds=100, position_seconds=99)
        session.refresh_from_db()

        self.assertEqual(session.status, Session.Status.COMPLETED)
        self.assertTrue(session.watch_completed)
        self.assertEqual(session.automation_error, "")


class WatchViewTests(TestCase):
    def test_watch_next_starts_continuous_sequence_without_video_count_limit(self):
        Session.objects.create(session_name="Pending Session", video_name="Pending Video.mp4")

        with patch("sessions.views._continuous_watch_is_running", return_value=False), patch(
            "sessions.views._start_continuous_watch",
            return_value=True,
        ) as start_watch:
            response = self.client.post(reverse("sessions:watch_next"), {"max_wait_minutes": "360"})

        self.assertEqual(response.status_code, 302)
        start_watch.assert_called_once_with(max_wait_seconds=360 * 60)

    def test_watch_next_requests_stop_when_continuous_watch_is_running(self):
        with patch("sessions.views._continuous_watch_is_running", return_value=True), patch(
            "sessions.views._request_continuous_watch_stop",
            return_value=True,
        ) as request_stop:
            response = self.client.post(reverse("sessions:watch_next"), {"max_wait_minutes": "360"})

        self.assertEqual(response.status_code, 302)
        request_stop.assert_called_once_with()


class WatchResumeTests(TestCase):
    def test_next_uncompleted_session_prioritizes_in_progress_session(self):
        fresh = Session.objects.create(
            session_name="Fresh Session",
            video_name="Fresh Video.mp4",
            sharepoint_modified_at=timezone.make_aware(datetime(2026, 1, 1)),
        )
        resumed = Session.objects.create(
            session_name="Resume Session",
            video_name="Resume Video.mp4",
            status=Session.Status.WATCHING,
            last_position_seconds=120,
            progress_seconds=120,
            duration_seconds=600,
            last_watched_at=timezone.now(),
        )

        self.assertEqual(_next_uncompleted_session(), resumed)
        self.assertNotEqual(_next_uncompleted_session(), fresh)

    def test_next_uncompleted_session_skips_error_placeholder_without_progress(self):
        placeholder = Session.objects.create(
            session_name="Truncated Placeholder",
            video_name="Truncated Placeholder",
            status=Session.Status.ERROR,
            automation_error="SharePoint에서 동영상을 찾지 못했습니다.",
        )
        real_video = Session.objects.create(
            session_name="Real Session",
            video_name="Real Video.mp4",
            status=Session.Status.PENDING,
        )

        self.assertEqual(_next_uncompleted_session(), real_video)
        self.assertNotEqual(_next_uncompleted_session(), placeholder)

    def test_next_uncompleted_session_retries_error_session_with_progress(self):
        fresh = Session.objects.create(session_name="Fresh Session", video_name="Fresh Video.mp4")
        retryable = Session.objects.create(
            session_name="Retryable Session",
            video_name="Retryable Video.mp4",
            status=Session.Status.ERROR,
            last_position_seconds=120,
            progress_seconds=120,
            duration_seconds=600,
            last_watched_at=timezone.now(),
        )

        self.assertEqual(_next_uncompleted_session(), retryable)
        self.assertNotEqual(_next_uncompleted_session(), fresh)

    def test_resume_position_rewinds_saved_progress(self):
        session = Session(
            session_name="Resume Session",
            video_name="Resume Video.mp4",
            last_position_seconds=180,
            duration_seconds=600,
        )

        self.assertEqual(_resume_position_seconds(session), 120)

    def test_resume_position_starts_from_beginning_for_short_progress(self):
        session = Session(
            session_name="Resume Session",
            video_name="Resume Video.mp4",
            last_position_seconds=20,
            duration_seconds=600,
        )

        self.assertEqual(_resume_position_seconds(session), 0)

    def test_seek_to_resume_position_sets_media_current_time(self):
        class FakePage:
            def __init__(self):
                self.position = None

            def evaluate(self, script, position):
                self.position = position
                return position

        session = Session(
            session_name="Resume Session",
            video_name="Resume Video.mp4",
            last_position_seconds=180,
            duration_seconds=600,
        )
        page = FakePage()

        self.assertEqual(_seek_to_resume_position(page, session), 120)
        self.assertEqual(page.position, 120)

    def test_save_current_media_progress_persists_position_for_stop_resume(self):
        class FakePage:
            def evaluate(self, script):
                return {
                    "currentTime": 245,
                    "duration": 1000,
                    "ended": False,
                    "paused": False,
                }

        session = Session.objects.create(
            session_name="Resume Session",
            video_name="Resume Video.mp4",
            status=Session.Status.WATCHING,
        )

        _save_current_media_progress(FakePage(), session, log_label="Saved progress on stop")
        session.refresh_from_db()

        self.assertEqual(session.last_position_seconds, 245)
        self.assertEqual(session.progress_seconds, 245)
        self.assertEqual(session.duration_seconds, 1000)
        self.assertIsNotNone(session.last_watched_at)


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

    def test_known_session_folder_is_traversed_not_treated_as_video(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "Week 1",
                    "href": "",
                    "rowText": "Week 1\\n2025년 5월 8일\\n3개 항목",
                    "modifiedText": "2025년 5월 8일",
                }
            ],
            known_session_names={_normalize_text("Week 1"): "Week 1"},
            current_folder_url="https://example.sharepoint.com/personal/user/_layouts/15/onedrive.aspx?id=%2Fpersonal%2Fuser%2FDocuments%2FRecordings",
            parent_name="",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(files, [])
        self.assertEqual(len(folders), 1)
        self.assertEqual(folders[0].session_name, "Week 1")

    def test_known_session_non_video_entry_is_not_returned_as_file(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "Week 1",
                    "href": "",
                    "rowText": "Week 1",
                    "modifiedText": "",
                }
            ],
            known_session_names={_normalize_text("Week 1"): "Week 1"},
            current_folder_url="https://example.sharepoint.com/root",
            parent_name="",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(files, [])
        self.assertEqual(folders, [])

    def test_date_child_folder_under_known_session_is_traversed(self):
        files, folders = _entries_to_files_and_folders(
            [
                {
                    "text": "08 May",
                    "href": "",
                    "rowText": "08 May\\nMay 7, 2025\\n2 items",
                    "modifiedText": "May 7, 2025",
                }
            ],
            known_session_names={_normalize_text("Week 1"): "Week 1"},
            current_folder_url="https://example.sharepoint.com/personal/user/_layouts/15/onedrive.aspx?id=%2Fpersonal%2Fuser%2FDocuments%2FRecordings%2FWeek%201",
            parent_name="Week 1",
            root_url="https://example.sharepoint.com/root",
        )

        self.assertEqual(files, [])
        self.assertEqual(len(folders), 1)
        self.assertEqual(folders[0].name, "08 May")
        self.assertEqual(folders[0].session_name, "Week 1")


class SharePointSyncTests(TestCase):
    def test_real_videos_replace_unwatched_placeholder_session(self):
        Session.objects.create(session_name="Week 1", video_name="Week 1")

        with patch(
            "sessions.services.sharepoint_browser.collect_sharepoint_files",
            return_value=[
                SharePointFile(
                    name="08 May recording.mp4",
                    url="https://example.sharepoint.com/08-may.mp4",
                    parent_name="Week 1",
                    folder_url="https://example.sharepoint.com/week-1/08-may",
                ),
                SharePointFile(
                    name="07 May recording.mp4",
                    url="https://example.sharepoint.com/07-may.mp4",
                    parent_name="Week 1",
                    folder_url="https://example.sharepoint.com/week-1/07-may",
                ),
                SharePointFile(
                    name="06 May recording.mp4",
                    url="https://example.sharepoint.com/06-may.mp4",
                    parent_name="Week 1",
                    folder_url="https://example.sharepoint.com/week-1/06-may",
                ),
            ],
        ):
            sync_sharepoint_folder("https://example.sharepoint.com/root")

        self.assertFalse(Session.objects.filter(session_name="Week 1", video_name="Week 1").exists())
        self.assertEqual(Session.objects.filter(session_name="Week 1").count(), 3)
