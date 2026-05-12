import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, unquote, urlparse, urlunparse

from django.conf import settings
from django.db.models import Case, IntegerField, When
from django.utils import timezone
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from sessions.models import Session


VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv", ".wmv")
ANSI_RESET = "\033[0m"
ANSI_COLORS = {
    "info": "\033[36m",
    "scan": "\033[35m",
    "folder": "\033[34m",
    "video": "\033[32m",
    "new": "\033[92m",
    "existing": "\033[93m",
    "skip": "\033[90m",
    "delete": "\033[91m",
    "done": "\033[96m",
    "watch": "\033[95m",
    "progress": "\033[94m",
    "error": "\033[91m",
}


def _log_sync(message, level="info"):
    color = ANSI_COLORS.get(level, ANSI_COLORS["info"])
    print(f"{color}[Sync] {message}{ANSI_RESET}", flush=True)


def _log_watch(message, level="watch"):
    color = ANSI_COLORS.get(level, ANSI_COLORS["watch"])
    print(f"{color}[Watch] {message}{ANSI_RESET}", flush=True)


@dataclass
class SharePointFile:
    name: str
    url: str
    file_id: str = ""
    size: int | None = None
    modified_at: datetime | None = None
    parent_name: str = ""
    folder_url: str = ""


@dataclass
class SharePointFolder:
    name: str
    url: str
    modified_at: datetime | None = None
    session_name: str = ""
    depth: int = 0


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    skipped: int = 0


@dataclass
class WatchResult:
    session_id: int
    completed: bool
    screenshot_path: str = ""
    error: str = ""
    stopped: bool = False


@dataclass
class WatchBatchResult:
    attempted: int = 0
    completed: int = 0
    failed: int = 0
    stopped: bool = False
    results: list[WatchResult] = field(default_factory=list)


def _settings():
    return settings.WATCH_TRACKER


def _profile_dir():
    return Path(_settings()["PLAYWRIGHT_PROFILE_DIR"])


def _is_video_name(name):
    return name.lower().endswith(VIDEO_EXTENSIONS)


def _file_id_from_url(url):
    parsed = urlparse(url)
    return unquote(parsed.query or parsed.path)


def _child_sharepoint_url(parent_url, child_name):
    if not parent_url or not child_name:
        return ""
    parsed = urlparse(parent_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    current_id = query.get("id", [""])[0]
    if not current_id:
        return ""
    child_id = f"{unquote(current_id).rstrip('/')}/{child_name}"
    query["id"] = [child_id]
    encoded_query = urlencode(query, doseq=True, quote_via=quote)
    return urlunparse(parsed._replace(query=encoded_query))


def _same_site_url(url, root_url):
    if not url:
        return False
    parsed = urlparse(url)
    root = urlparse(root_url)
    if parsed.scheme not in {"http", "https"}:
        return False
    return parsed.netloc.lower() == root.netloc.lower()


def _normalize_text(value):
    text = (value or "").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\b([a-z0-9]+)[’']s\b", r"\1s", text)
    text = re.sub(r"[’'`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _matching_known_session_name(text, known_session_names):
    normalized = _normalize_text(text)
    if not normalized:
        return ""
    items = known_session_names.items() if hasattr(known_session_names, "items") else ((name, name) for name in known_session_names)
    for normalized_name, original_name in items:
        if normalized_name in normalized or normalized in normalized_name:
            return original_name
    return ""


def _is_probable_folder_entry(entry, root_url):
    name = (entry.get("text") or "").strip()
    href = (entry.get("href") or "").strip()
    if not name:
        return False
    if _is_video_name(name):
        return False
    if href and not _same_site_url(href, root_url):
        return False
    normalized = _normalize_text(name)
    ignored_names = {
        "download",
        "edit",
        "excel",
        "file",
        "files",
        "home",
        "modified",
        "my files",
        "name",
        "new",
        "open",
        "share",
        "sort",
        "sync",
        "upload",
    }
    if not normalized or normalized in ignored_names:
        return False
    if len(normalized) < 3:
        return False
    return True


def _is_known_session_folder(name, row_text, known_session_names):
    if not known_session_names:
        return False
    text = " ".join([name or "", row_text or ""])
    return bool(_matching_known_session_name(text, known_session_names))


def _parse_sharepoint_modified_at(text):
    if not text:
        return None

    normalized = re.sub(r"\s+", " ", text).strip()
    now = timezone.localtime()
    lower = normalized.lower()

    if "yesterday" in lower:
        return (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if "today" in lower:
        return now

    candidates = []
    patterns = [
        r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[ T,]+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|am|pm)?)?",
        r"\d{1,2}[-/.]\d{1,2}[-/.]\d{4}(?:[ T,]+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|am|pm)?)?",
        r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}(?:,?\s+\d{1,2}:\d{2}\s*(?:AM|PM|am|pm)?)?",
        r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}(?:,?\s+\d{1,2}:\d{2}\s*(?:AM|PM|am|pm)?)?",
        r"\d{4}년\s*\d{1,2}월\s*\d{1,2}일(?:\s*\d{1,2}:\d{2})?",
    ]
    for pattern in patterns:
        candidates.extend(match.group(0) for match in re.finditer(pattern, normalized))

    formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y",
        "%d/%m/%Y %I:%M %p",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d %B %Y %I:%M %p",
        "%d %B %Y %H:%M",
        "%d %B %Y",
        "%d %b %Y %I:%M %p",
        "%d %b %Y %H:%M",
        "%d %b %Y",
        "%B %d %Y %I:%M %p",
        "%B %d %Y %H:%M",
        "%B %d %Y",
        "%B %d, %Y %I:%M %p",
        "%B %d, %Y %H:%M",
        "%B %d, %Y",
        "%b %d %Y %I:%M %p",
        "%b %d %Y %H:%M",
        "%b %d %Y",
        "%b %d, %Y %I:%M %p",
        "%b %d, %Y %H:%M",
        "%b %d, %Y",
        "%Y년 %m월 %d일 %H:%M",
        "%Y년 %m월 %d일",
    ]
    for candidate in candidates:
        variants = [
            candidate.replace(".", "/").strip(),
            candidate.replace(".", "/").replace(",", "").strip(),
        ]
        for cleaned in variants:
            for fmt in formats:
                try:
                    parsed = datetime.strptime(cleaned, fmt)
                except ValueError:
                    continue
                if timezone.is_naive(parsed):
                    return timezone.make_aware(parsed, timezone.get_current_timezone())
                return parsed
    return None


def _launch_context(playwright):
    _profile_dir().mkdir(parents=True, exist_ok=True)
    try:
        return playwright.chromium.launch_persistent_context(
            user_data_dir=str(_profile_dir()),
            headless=False,
            accept_downloads=True,
            viewport={"width": 1440, "height": 1000},
            locale="ko-KR",
            args=["--lang=ko-KR"],
        )
    except PlaywrightError as exc:
        message = str(exc)
        if "Target page, context or browser has been closed" in message:
            raise RuntimeError(
                "자동화 브라우저 프로필이 이미 열려 있거나 잠겨 있습니다. "
                "이전에 열린 Chromium/Chrome 창을 모두 닫고 다시 시도해 주세요."
            ) from exc
        raise


def _extract_sharepoint_entries(page):
    return page.locator("body").evaluate(
        """() => {
            const rowSelectors = [
                '[data-automationid="DetailsRow"]',
                '.ms-DetailsRow',
                '[role="row"]',
                'tr'
            ];
            const rows = Array.from(document.querySelectorAll(rowSelectors.join(',')));
            const getText = el => (el?.innerText || el?.textContent || '').trim();
            const getNameText = row => {
                const selectors = [
                    '[data-automation-key="name"]',
                    '[data-automation-key="Name"]',
                    '[data-automationid="FieldRenderer-name"]',
                    '[data-automationid="FieldRenderer-name-title"]',
                    '[role="gridcell"]',
                    'td'
                ];
                for (const selector of selectors) {
                    const el = row.querySelector(selector);
                    const text = getText(el);
                    if (text) return text.split('\\n').map(part => part.trim()).filter(Boolean)[0] || text;
                }
                const rowText = getText(row);
                return rowText.split('\\n').map(part => part.trim()).filter(Boolean)[0] || '';
            };
            const getPrimaryHref = row => {
                const link = row.querySelector('a[href]');
                return link?.href || '';
            };
            const getModifiedText = row => {
                const selectors = [
                    '[data-automation-key*="Modified" i]',
                    '[data-automationid*="Modified" i]',
                    '[aria-label*="Modified" i]',
                    '[title*="Modified" i]'
                ];
                const pieces = [];
                for (const selector of selectors) {
                    row.querySelectorAll(selector).forEach(el => {
                        pieces.push(el.getAttribute('aria-label') || '');
                        pieces.push(el.getAttribute('title') || '');
                        pieces.push(getText(el));
                    });
                }
                pieces.push(row.getAttribute('aria-label') || '');
                pieces.push(row.getAttribute('title') || '');
                pieces.push(getText(row));
                return pieces.filter(Boolean).join(' ');
            };
            const entries = [];
            for (const row of rows) {
                const nameText = getNameText(row);
                const primaryHref = getPrimaryHref(row);
                const rowEntry = {
                    text: nameText,
                    href: primaryHref,
                    rowText: getText(row),
                    modifiedText: getModifiedText(row)
                };
                entries.push(rowEntry);
                row.querySelectorAll('a').forEach(a => {
                    entries.push({
                        text: getText(a),
                        href: a.href || '',
                        rowText: getText(row),
                        modifiedText: getModifiedText(row)
                    });
                });
            }
            if (!entries.length) {
                document.querySelectorAll('a').forEach(a => {
                    entries.push({
                        text: getText(a),
                        href: a.href || '',
                        rowText: '',
                        modifiedText: ''
                    });
                });
            }
            return entries;
        }"""
    )


def _has_sharepoint_file_entries(entries, known_session_names):
    for entry in entries:
        name = entry.get("text", "").strip()
        href = entry.get("href", "").strip()
        if not name and href:
            name = unquote(Path(urlparse(href).path).name)
        text_to_match = " ".join([name, entry.get("rowText", "")])
        if name and _is_video_name(name):
            return True
        if _is_probable_folder_entry(entry, "") or _matching_known_session_name(text_to_match, known_session_names):
            return True
    return False


def _entry_key(entry):
    return (
        _normalize_text(entry.get("text", "")),
        entry.get("href", "").strip(),
        _normalize_text(entry.get("rowText", "")),
    )


def _merge_entries(existing, incoming):
    seen = {_entry_key(entry) for entry in existing}
    added = 0
    for entry in incoming:
        key = _entry_key(entry)
        if key in seen:
            continue
        seen.add(key)
        existing.append(entry)
        added += 1
    return added


def _matched_session_names(entries, known_session_names):
    matched = set()
    for entry in entries:
        name = entry.get("text", "").strip()
        row_text = entry.get("rowText", "")
        match = _matching_known_session_name(" ".join([name, row_text]), known_session_names)
        if match:
            matched.add(_normalize_text(match))
    return matched


def _scroll_sharepoint_list(page):
    return page.evaluate(
        """() => {
            const selectors = [
                '[data-automationid="DetailsList"]',
                '[data-automationid="DetailsList-contentWrapper"]',
                '[role="grid"]',
                '[role="main"]',
                '.ms-ScrollablePane--contentContainer',
                '.od-List',
                'main'
            ];
            const candidates = [];
            for (const selector of selectors) {
                document.querySelectorAll(selector).forEach(el => {
                    if (el.scrollHeight > el.clientHeight + 20) candidates.push(el);
                });
            }
            document.querySelectorAll('div').forEach(el => {
                if (el.scrollHeight > el.clientHeight + 120) candidates.push(el);
            });
            const unique = Array.from(new Set(candidates));
            unique.sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
            const scroller = unique[0] || document.scrollingElement || document.documentElement;
            const before = scroller.scrollTop;
            const step = Math.max(500, Math.floor((scroller.clientHeight || window.innerHeight) * 0.85));
            scroller.scrollTop = Math.min(scroller.scrollTop + step, scroller.scrollHeight);
            window.scrollBy(0, step);
            return {
                before,
                after: scroller.scrollTop,
                max: Math.max(0, scroller.scrollHeight - scroller.clientHeight)
            };
        }"""
    )


def _collect_entries_with_scrolling(page, initial_entries, known_session_names):
    entries = list(initial_entries)
    unchanged_steps = 0
    previous_matched = _matched_session_names(entries, known_session_names)

    for _ in range(80):
        scroll_state = _scroll_sharepoint_list(page)
        page.wait_for_timeout(1200)
        try:
            added = _merge_entries(entries, _extract_sharepoint_entries(page))
        except Exception:
            added = 0

        current_matched = _matched_session_names(entries, known_session_names)
        if added == 0 and current_matched == previous_matched:
            unchanged_steps += 1
        else:
            unchanged_steps = 0
        previous_matched = current_matched

        at_bottom = scroll_state.get("after", 0) >= scroll_state.get("max", 0) - 5
        if unchanged_steps >= 5 and at_bottom:
            break
        if unchanged_steps >= 8:
            break

    return entries


def _entry_modified_at(entry):
    return _parse_sharepoint_modified_at(
        " ".join(
            [
                entry.get("modifiedText", ""),
                entry.get("rowText", ""),
            ]
        )
    )


def _entry_is_folder(entry, root_url, known_session_names):
    name = entry.get("text", "").strip()
    href = entry.get("href", "").strip()
    if not name and href:
        name = unquote(Path(urlparse(href).path).name)
    if not name or _is_video_name(name):
        return False
    row_text = entry.get("rowText", "")
    if _is_known_session_folder(name, row_text, known_session_names):
        return True
    if _is_probable_folder_entry(entry, root_url):
        return True
    normalized_row = _normalize_text(row_text)
    return "item" in normalized_row or "items" in normalized_row or "항목" in row_text


def _entries_to_files_and_folders(entries, known_session_names, current_folder_url, parent_name, root_url):
    files = []
    folders = []
    seen_files = set()
    seen_folders = set()

    for entry in entries:
        name = entry.get("text", "").strip()
        href = entry.get("href", "").strip()
        if not name and href:
            name = unquote(Path(urlparse(href).path).name)

        row_text = entry.get("rowText", "")
        matched_known_session = _matching_known_session_name(
            " ".join([name, row_text]),
            known_session_names,
        )
        if not name:
            continue

        modified_at = _entry_modified_at(entry)
        if _is_video_name(name):
            key = (name.lower(), href or current_folder_url, parent_name)
            if key in seen_files:
                continue
            seen_files.add(key)
            files.append(
                SharePointFile(
                    name=name,
                    url=href or current_folder_url,
                    file_id=_file_id_from_url(href or name),
                    modified_at=modified_at,
                    parent_name=parent_name,
                    folder_url=current_folder_url,
                )
            )
            continue

        if _entry_is_folder(entry, root_url, known_session_names):
            folder_url = href or _child_sharepoint_url(current_folder_url, name)
            if not folder_url:
                continue
            folder_key = folder_url.lower()
            if folder_key in seen_folders:
                continue
            seen_folders.add(folder_key)
            folders.append(
                SharePointFolder(
                    name=name,
                    url=folder_url,
                    modified_at=modified_at,
                    session_name=parent_name or matched_known_session or name,
                )
            )
            continue

    return files, folders


def _wait_for_sharepoint_entries(page, wait_seconds, known_session_names):
    deadline = time.monotonic() + wait_seconds
    last_entries = []
    authenticated_seen_at = None
    while True:
        try:
            entries = _extract_sharepoint_entries(page)
        except Exception:
            entries = []
        if _has_sharepoint_file_entries(entries, known_session_names):
            return entries
        current_url = page.url.lower()
        if "login.microsoftonline.com" not in current_url and "sharepoint.com" in current_url:
            authenticated_seen_at = authenticated_seen_at or time.monotonic()
            if time.monotonic() - authenticated_seen_at >= 8:
                return entries
        last_entries = entries
        if time.monotonic() >= deadline:
            return last_entries
        page.wait_for_timeout(2000)


def collect_sharepoint_files(folder_url, wait_seconds=600, known_session_names=None):
    known_session_names = known_session_names or set()
    _log_sync("Start browser-based sync.", "info")
    with sync_playwright() as playwright:
        context = _launch_context(playwright)
        page = context.new_page()
        files = []
        seen_file_keys = set()
        visited_folders = set()
        queue = [SharePointFolder(name="", url=folder_url, session_name="", depth=0)]
        max_folders = 150

        while queue and len(visited_folders) < max_folders:
            folder = queue.pop(0)
            folder_key = folder.url.lower()
            if folder_key in visited_folders:
                continue
            visited_folders.add(folder_key)

            current_wait_seconds = wait_seconds if not folder.name else min(wait_seconds, 45)
            current_session_name = folder.session_name or folder.name
            folder_label = folder.name or "ROOT"
            _log_sync(f"Open folder: {folder_label} / session={current_session_name or '-'} / depth={folder.depth}", "folder")
            page.goto(folder.url, wait_until="domcontentloaded")
            entries = _wait_for_sharepoint_entries(page, current_wait_seconds, known_session_names)
            entries = _collect_entries_with_scrolling(page, entries, known_session_names)
            folder_files, child_folders = _entries_to_files_and_folders(
                entries,
                known_session_names,
                current_folder_url=folder.url,
                parent_name=current_session_name,
                root_url=folder_url,
            )
            _log_sync(
                f"Scanned folder: {folder_label} / entries={len(entries)} / "
                f"videos={len(folder_files)} / child_folders={len(child_folders)}",
                "scan",
            )

            for file in folder_files:
                key = (file.name.lower(), file.url.lower(), file.parent_name.lower())
                if key in seen_file_keys:
                    _log_sync(f"Skip duplicate video: session={file.parent_name or '-'} / video={file.name}", "skip")
                    continue
                seen_file_keys.add(key)
                files.append(file)
                _log_sync(f"Found video: session={file.parent_name or '-'} / video={file.name}", "video")

            next_folders = []
            for child_folder in child_folders:
                child_key = child_folder.url.lower()
                if child_key not in visited_folders:
                    child_folder.session_name = current_session_name or child_folder.name
                    child_folder.depth = folder.depth + 1
                    next_folders.append(child_folder)
                    _log_sync(f"Queue child folder: {child_folder.name} / session={child_folder.session_name}", "folder")
            queue = next_folders + queue
            total_known_folders = len(visited_folders) + len(queue)
            _log_sync(
                f"Progress: folders={len(visited_folders)}/{total_known_folders} done / "
                f"queued={len(queue)} / videos_found={len(files)}",
                "done",
            )

        context.close()
        _log_sync(f"Browser scan complete: videos={len(files)}, visited_folders={len(visited_folders)}", "done")
        return files


def sync_sharepoint_folder(folder_url, wait_seconds=600):
    _log_sync("Start DB sync.", "info")
    known_session_names = {
        _normalize_text(name): name
        for name in Session.objects.values_list("session_name", flat=True)
    }
    _log_sync(f"Loaded existing DB sessions: {len(known_session_names)}", "info")
    files = collect_sharepoint_files(
        folder_url,
        wait_seconds=wait_seconds,
        known_session_names=known_session_names,
    )
    result = SyncResult()
    now = timezone.now()
    parents_with_real_videos = {
        file.parent_name
        for file in files
        if file.parent_name and _is_video_name(file.name)
    }
    if parents_with_real_videos:
        deleted_count, _ = Session.objects.filter(
            session_name__in=parents_with_real_videos,
            video_name__in=parents_with_real_videos,
            watch_started=False,
            watch_completed=False,
        ).delete()
        if deleted_count:
            _log_sync(f"Deleted placeholder sessions: {deleted_count}", "delete")

    for file in files:
        session = (
            Session.objects.filter(video_name__iexact=file.name).first()
            or Session.objects.filter(session_name__iexact=file.name).first()
        )
        if not session and not _is_video_name(file.name):
            result.skipped += 1
            _log_sync(f"DB skip non-video item: {file.name}", "skip")
            continue

        state_label = "EXISTING" if session else "NEW"
        state_level = "existing" if session else "new"
        _log_sync(
            f"Video status: {state_label} / session={file.parent_name or (session.session_name if session else '-')} / video={file.name}",
            state_level,
        )

        defaults = {
            "video_name": file.name,
            "sharepoint_url": file.url,
            "source_file_id": file.file_id,
            "source_folder_url": file.folder_url or folder_url,
            "sharepoint_modified_at": file.modified_at,
            "file_size": file.size,
            "synced_from_sharepoint_at": now,
        }
        if session:
            for field, value in defaults.items():
                setattr(session, field, value)
            session.save()
            result.updated += 1
            _log_sync(f"DB update: session={session.session_name} / video={file.name}", "existing")
        else:
            created_session = Session.objects.create(
                session_name=file.parent_name or Path(file.name).stem,
                status=Session.Status.PENDING,
                **defaults,
            )
            result.created += 1
            _log_sync(f"DB create: session={created_session.session_name} / video={file.name}", "new")

    _log_sync(f"DB sync complete: created={result.created}, updated={result.updated}, skipped={result.skipped}", "done")
    return result


def _media_state(page):
    return page.evaluate(
        """() => {
            const media = Array.from(document.querySelectorAll('video, audio'))
                .filter(el => Number.isFinite(el.duration) && el.duration > 0)[0];
            if (!media) return null;
            return {
                currentTime: media.currentTime || 0,
                duration: media.duration || 0,
                ended: media.ended || false,
                paused: media.paused || false
            };
        }"""
    )


def _click_play_if_needed(page):
    candidates = [
        "button[aria-label*='Play']",
        "button[title*='Play']",
        "button:has-text('Play')",
        "button:has-text('재생')",
    ]
    for selector in candidates:
        try:
            button = page.locator(selector).first
            if button.count():
                button.click(timeout=2000)
                return True
        except Exception:
            continue
    try:
        page.keyboard.press("Space")
        return True
    except Exception:
        return False


def _pause_media_for_screenshot(page):
    try:
        page.evaluate(
            """() => {
                const media = Array.from(document.querySelectorAll('video, audio'))[0];
                if (media) media.pause();
            }"""
        )
        return True
    except Exception:
        return False


def _wait_for_media(page, timeout_ms=15000):
    deadline = time.monotonic() + (timeout_ms / 1000)
    while time.monotonic() < deadline:
        try:
            if _media_state(page) is not None:
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return False


def _video_click_terms(session):
    video_name = session.video_name or session.session_name
    stem = Path(video_name).stem
    terms = [video_name, stem]
    if len(stem) > 35:
        terms.append(stem[:35])
    return [term for term in dict.fromkeys(terms) if term]


def _click_video_from_listing(page, session):
    selected_term = ""
    for term in _video_click_terms(session):
        pattern = re.compile(re.escape(term), re.IGNORECASE)
        try:
            target = page.get_by_text(pattern).first
            if not target.count():
                continue
            selected_term = term
            break
        except Exception as exc:
            _log_watch(f"Video item lookup failed for term='{term}': {exc}", "progress")
            continue

    if not selected_term:
        return False

    pattern = re.compile(re.escape(selected_term), re.IGNORECASE)
    try:
        target = page.get_by_text(pattern).first
        _log_watch(f"Click video item in folder listing once: {selected_term}", "progress")
        opened_page = None
        clicked = False
        try:
            with page.context.expect_page(timeout=5000) as page_info:
                target.click(timeout=5000)
                clicked = True
            opened_page = page_info.value
            opened_page.wait_for_load_state("domcontentloaded", timeout=15000)
            _log_watch(f"Video opened in a new tab: {opened_page.url}", "progress")
        except Exception:
            if not clicked:
                target.click(timeout=5000)
    except Exception as exc:
        _log_watch(f"Video item click failed for term='{selected_term}': {exc}", "progress")
        return None

    candidate_pages = [opened_page, page] if opened_page else [page]
    for candidate_page in candidate_pages:
        if candidate_page and _wait_for_media(candidate_page, timeout_ms=90000):
            return candidate_page

    _log_watch(
        f"Video item was clicked, but no video player appeared within 90 seconds: {selected_term}",
        "error",
    )
    return None


def _open_session_page(page, session):
    target_url = session.sharepoint_url or session.source_folder_url or _settings()["DEFAULT_SHAREPOINT_URL"]
    _log_watch(f"Navigate to SharePoint location: {target_url}", "progress")
    page.goto(target_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)

    if _wait_for_media(page, timeout_ms=5000):
        return page

    video_page = _click_video_from_listing(page, session)
    if video_page:
        _click_play_if_needed(video_page)
        return video_page

    raise RuntimeError(f"SharePoint에서 동영상을 찾지 못했습니다: {session.video_name or session.session_name}")


def _next_uncompleted_session():
    return (
        Session.objects.filter(watch_completed=False)
        .exclude(status=Session.Status.NOT_FOUND)
        .exclude(status=Session.Status.ERROR, last_position_seconds__lte=30)
        .annotate(
            resume_priority=Case(
                When(status=Session.Status.WATCHING, then=0),
                When(last_position_seconds__gt=30, then=1),
                default=2,
                output_field=IntegerField(),
            )
        )
        .order_by("resume_priority", "-last_watched_at", "-sharepoint_modified_at", "created_at")
        .first()
    )


def watch_next_uncompleted(max_wait_seconds=None):
    session = _next_uncompleted_session()
    if not session:
        _log_watch("No pending videos found.", "done")
        return None
    return watch_session(session, max_wait_seconds=max_wait_seconds)


def watch_uncompleted_sequence(max_wait_seconds=None, max_sessions=None, stop_event=None):
    max_wait_seconds = max_wait_seconds or 60 * 60 * 6
    result = WatchBatchResult()
    pending_count = Session.objects.filter(watch_completed=False).exclude(status=Session.Status.NOT_FOUND).count()
    limit_label = max_sessions if max_sessions is not None else "until-empty"
    _log_watch(f"Start continuous watch: pending={pending_count}, max_sessions={limit_label}", "watch")
    if pending_count == 0:
        _log_watch("No pending videos found.", "done")
        return result

    with sync_playwright() as playwright:
        context = _launch_context(playwright)
        try:
            index = 1
            while max_sessions is None or index <= max_sessions:
                if stop_event and stop_event.is_set():
                    result.stopped = True
                    _log_watch("Continuous watch stop requested before opening next video.", "error")
                    break

                session = _next_uncompleted_session()
                if not session:
                    _log_watch("All pending videos are completed.", "done")
                    break

                _log_watch(f"Queue item {index}: session={session.session_name} / video={session.video_name}", "watch")
                page = context.new_page()
                try:
                    item_result = _watch_session_on_page(page, session, max_wait_seconds=max_wait_seconds, stop_event=stop_event)
                finally:
                    for open_page in list(context.pages):
                        try:
                            open_page.close()
                        except Exception:
                            pass
                    _log_watch(f"Closed video tabs for session={session.session_name}", "progress")
                result.results.append(item_result)

                if item_result.completed:
                    result.attempted += 1
                    result.completed += 1
                    _log_watch(
                        f"Completed item {index}: session={session.session_name} / "
                        f"video={session.video_name} / screenshot={item_result.screenshot_path}",
                        "done",
                    )
                    index += 1
                    continue

                if item_result.stopped:
                    result.stopped = True
                    _log_watch(
                        f"Continuous watch stopped: session={session.session_name} / video={session.video_name}",
                        "error",
                    )
                    break

                result.attempted += 1
                result.failed += 1
                _log_watch(
                    f"Stop continuous watch after failure: session={session.session_name} / "
                    f"video={session.video_name} / error={item_result.error}",
                    "error",
                )
                break
        finally:
            context.close()

    remaining_count = Session.objects.filter(watch_completed=False).exclude(status=Session.Status.NOT_FOUND).count()
    _log_watch(
        f"Continuous watch finished: attempted={result.attempted}, completed={result.completed}, "
        f"failed={result.failed}, stopped={result.stopped}, remaining={remaining_count}",
        "done" if result.failed == 0 and not result.stopped else "error",
    )
    return result


def watch_session(session, max_wait_seconds=None):
    max_wait_seconds = max_wait_seconds or 60 * 60 * 6
    _log_watch(f"Start single watch: session={session.session_name} / video={session.video_name}", "watch")

    with sync_playwright() as playwright:
        context = _launch_context(playwright)
        page = context.new_page()
        try:
            return _watch_session_on_page(page, session, max_wait_seconds=max_wait_seconds)
        finally:
            context.close()


def _format_seconds(seconds):
    seconds = int(seconds or 0)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _resume_position_seconds(session, rewind_seconds=60, min_resume_seconds=30):
    position = session.last_position_seconds or session.progress_seconds or 0
    if position <= min_resume_seconds:
        return 0
    resume_position = max(position - rewind_seconds, 0)
    if session.duration_seconds and resume_position >= session.duration_seconds:
        return max(session.duration_seconds - rewind_seconds, 0)
    return resume_position


def _seek_to_resume_position(page, session):
    resume_position = _resume_position_seconds(session)
    original_position = session.last_position_seconds or session.progress_seconds or 0
    if resume_position <= 0:
        return 0

    try:
        applied_position = page.evaluate(
            """position => {
                const media = Array.from(document.querySelectorAll('video, audio'))
                    .filter(el => Number.isFinite(el.duration) && el.duration > 0)[0];
                if (!media) return null;
                media.currentTime = Math.min(position, Math.max(media.duration - 1, 0));
                return media.currentTime || 0;
            }""",
            resume_position,
        )
    except Exception as exc:
        _log_watch(f"Resume seek failed: {exc}", "error")
        return 0

    if applied_position is None:
        return 0

    _log_watch(
        f"Resume video from {_format_seconds(original_position)}, "
        f"rewound to {_format_seconds(applied_position)}",
        "progress",
    )
    return applied_position


def _save_current_media_progress(page, session, log_label="Saved progress"):
    state = _media_state(page)
    if state is None:
        return None

    duration = state["duration"]
    position = state["currentTime"]
    session.last_watched_at = timezone.now()
    session.duration_seconds = duration
    session.progress_seconds = position
    session.last_position_seconds = position
    session.save(
        update_fields=[
            "last_watched_at",
            "duration_seconds",
            "progress_seconds",
            "last_position_seconds",
            "updated_at",
        ]
    )
    percent = int((position / duration) * 100) if duration else 0
    _log_watch(
        f"{log_label}: {percent}% ({_format_seconds(position)} / {_format_seconds(duration)}) "
        f"paused={state['paused']} ended={state['ended']}",
        "progress",
    )
    return state


def _watch_session_on_page(page, session, max_wait_seconds, stop_event=None):
    completion_ratio = _settings()["WATCH_COMPLETION_RATIO"]
    try:
        _log_watch(f"Open video page: session={session.session_name} / video={session.video_name}", "watch")
        page = _open_session_page(page, session)
        session.mark_started()
        _log_watch(f"Marked started: id={session.id}", "progress")
        _seek_to_resume_position(page, session)
        _click_play_if_needed(page)

        start = time.monotonic()
        last_position = 0
        duration = None
        last_logged_percent = -1
        last_logged_at = 0
        while time.monotonic() - start < max_wait_seconds:
            if stop_event and stop_event.is_set():
                _log_watch("Stop requested; saving current video position before stopping.", "error")
                _save_current_media_progress(page, session, log_label="Saved progress on stop")
                session.status = Session.Status.PENDING
                session.save(update_fields=["status", "updated_at"])
                return WatchResult(session_id=session.id, completed=False, stopped=True)

            state = _save_current_media_progress(page, session)
            if state is None:
                _log_watch("Waiting for video player to appear.", "progress")
                _click_play_if_needed(page)
                page.wait_for_timeout(3000)
                continue

            duration = state["duration"]
            last_position = state["currentTime"]

            percent = int((last_position / duration) * 100) if duration else 0
            should_log_percent = percent >= last_logged_percent + 10
            should_log_time = time.monotonic() - last_logged_at >= 60
            if should_log_percent or should_log_time:
                last_logged_percent = max(last_logged_percent, percent)
                last_logged_at = time.monotonic()

            if state["ended"] or (duration and last_position / duration >= completion_ratio):
                _log_watch(
                    f"Completion detected at {_format_seconds(last_position)} / {_format_seconds(duration)}. "
                    "Saving screenshot before moving to the next video.",
                    "done",
                )
                _pause_media_for_screenshot(page)
                screenshot_path = _save_completion_screenshot(page, session)
                _log_watch(f"Completion screenshot saved: {screenshot_path}", "done")
                session.mark_completed(screenshot_path, duration_seconds=duration, position_seconds=last_position)
                return WatchResult(session_id=session.id, completed=True, screenshot_path=screenshot_path)

            if state["paused"]:
                _log_watch("Video is paused; trying to resume playback.", "progress")
                _click_play_if_needed(page)
            page.wait_for_timeout(5000)

        raise RuntimeError("제한 시간 안에 시청 완료를 감지하지 못했습니다.")
    except Exception as exc:
        session.status = Session.Status.ERROR
        session.automation_error = str(exc)
        session.save(update_fields=["status", "automation_error", "updated_at"])
        _log_watch(f"Watch failed: session={session.session_name} / video={session.video_name} / error={exc}", "error")
        return WatchResult(session_id=session.id, completed=False, error=str(exc))


def _save_completion_screenshot(page, session):
    screenshot_dir = Path(settings.MEDIA_ROOT) / "watch_screenshots"
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    filename = f"session-{session.id}-{timezone.now().strftime('%Y%m%d-%H%M%S')}.png"
    path = screenshot_dir / filename
    page.screenshot(path=str(path), full_page=False)
    return f"watch_screenshots/{filename}"
