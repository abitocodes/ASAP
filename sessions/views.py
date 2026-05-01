import threading

from django.contrib import messages
from django.db import close_old_connections
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import SharePointSyncForm, WatchForm
from .models import Session
from .services.sharepoint_browser import WatchBatchResult, sync_sharepoint_folder, watch_session, watch_uncompleted_sequence


_watch_lock = threading.Lock()
_watch_thread = None
_watch_stop_event = None
_watch_state = {
    "running": False,
    "started_at": None,
    "stop_requested": False,
    "last_result": None,
    "last_error": "",
}


def _watch_status_snapshot():
    global _watch_thread
    with _watch_lock:
        running = bool(_watch_thread and _watch_thread.is_alive())
        if not running and _watch_state["running"]:
            _watch_state["running"] = False
        last_result = _watch_state["last_result"]
        return {
            "running": running,
            "started_at": _watch_state["started_at"].isoformat() if _watch_state["started_at"] else None,
            "stop_requested": _watch_state["stop_requested"],
            "last_error": _watch_state["last_error"],
            "last_result": {
                "attempted": last_result.attempted,
                "completed": last_result.completed,
                "failed": last_result.failed,
                "stopped": last_result.stopped,
            }
            if last_result
            else None,
        }


def _continuous_watch_is_running():
    return _watch_status_snapshot()["running"]


def _request_continuous_watch_stop():
    with _watch_lock:
        if not (_watch_thread and _watch_thread.is_alive()):
            return False
        _watch_state["stop_requested"] = True
        if _watch_stop_event:
            _watch_stop_event.set()
        return True


def _run_continuous_watch(max_wait_seconds, stop_event):
    close_old_connections()
    result = WatchBatchResult()
    error = ""
    try:
        result = watch_uncompleted_sequence(max_wait_seconds=max_wait_seconds, max_sessions=None, stop_event=stop_event)
    except Exception as exc:
        error = str(exc)
    finally:
        close_old_connections()
        with _watch_lock:
            _watch_state["running"] = False
            _watch_state["stop_requested"] = False
            _watch_state["last_result"] = result
            _watch_state["last_error"] = error


def _start_continuous_watch(max_wait_seconds):
    global _watch_thread, _watch_stop_event
    with _watch_lock:
        if _watch_thread and _watch_thread.is_alive():
            return False
        _watch_stop_event = threading.Event()
        _watch_state["running"] = True
        _watch_state["started_at"] = timezone.now()
        _watch_state["stop_requested"] = False
        _watch_state["last_error"] = ""
        _watch_thread = threading.Thread(
            target=_run_continuous_watch,
            args=(max_wait_seconds, _watch_stop_event),
            daemon=True,
            name="continuous-watch",
        )
        _watch_thread.start()
        return True


def dashboard(request):
    sessions = Session.objects.order_by(
        F("sharepoint_modified_at").desc(nulls_last=True),
        "-synced_from_sharepoint_at",
        "session_name",
        "video_name",
    )
    status_counts = sessions.values("status").annotate(total=Count("id")).order_by("status")
    context = {
        "sessions": sessions[:500],
        "total_count": sessions.count(),
        "completed_count": sessions.filter(watch_completed=True).count(),
        "pending_count": sessions.filter(watch_completed=False).count(),
        "error_count": sessions.filter(status=Session.Status.ERROR).count(),
        "status_counts": status_counts,
        "sync_form": SharePointSyncForm(),
        "watch_form": WatchForm(),
        "continuous_watch": _watch_status_snapshot(),
    }
    return render(request, "sessions/dashboard.html", context)


@require_POST
def sync_sharepoint(request):
    form = SharePointSyncForm(request.POST)
    if form.is_valid():
        try:
            result = sync_sharepoint_folder(
                form.cleaned_data["folder_url"],
                wait_seconds=form.cleaned_data["login_wait_minutes"] * 60,
            )
            messages.success(request, f"SharePoint 동기화 완료: 생성 {result.created}개, 업데이트 {result.updated}개")
        except Exception as exc:
            messages.error(request, f"SharePoint 동기화 실패: {exc}")
    else:
        messages.error(request, "SharePoint URL을 확인해 주세요.")
    return redirect("sessions:dashboard")


@require_POST
def watch_next(request):
    form = WatchForm(request.POST)
    if _continuous_watch_is_running():
        if _request_continuous_watch_stop():
            messages.info(request, "연속 시청 정지를 요청했습니다. 현재 처리 중인 동영상 루프가 멈추면 종료됩니다.")
        else:
            messages.info(request, "실행 중인 연속 시청 작업이 없습니다.")
        return redirect("sessions:dashboard")

    if form.is_valid():
        try:
            minutes = form.cleaned_data["max_wait_minutes"]
            pending_count = Session.objects.filter(watch_completed=False).exclude(status=Session.Status.NOT_FOUND).count()
            if pending_count == 0:
                messages.info(request, "시청할 미완료 동영상이 없습니다.")
            elif _start_continuous_watch(max_wait_seconds=minutes * 60):
                messages.success(request, f"연속 시청을 시작했습니다. 미완료 동영상 {pending_count}개를 순서대로 시청합니다.")
            else:
                messages.info(request, "연속 시청이 이미 실행 중입니다.")
        except Exception as exc:
            messages.error(request, f"동영상 시청 자동화 실패: {exc}")
    else:
        messages.error(request, "최대 대기 시간을 확인해 주세요.")
    return redirect("sessions:dashboard")


@require_POST
def watch_one(request, pk):
    session = get_object_or_404(Session, pk=pk)
    form = WatchForm(request.POST)
    if form.is_valid():
        result = watch_session(session, max_wait_seconds=form.cleaned_data["max_wait_minutes"] * 60)
        if result.completed:
            messages.success(request, f"'{session}' 시청 완료가 기록되었습니다.")
        else:
            messages.error(request, f"'{session}' 시청 자동화 실패: {result.error}")
    return redirect("sessions:dashboard")


@require_POST
def mark_not_found(request, pk):
    session = get_object_or_404(Session, pk=pk)
    session.status = Session.Status.NOT_FOUND
    session.save(update_fields=["status", "updated_at"])
    messages.info(request, f"'{session}' 항목을 파일 없음으로 표시했습니다.")
    return redirect("sessions:dashboard")


def status_api(request):
    return JsonResponse(
        {
            "total": Session.objects.count(),
            "completed": Session.objects.filter(watch_completed=True).count(),
            "pending": Session.objects.filter(Q(watch_completed=False) & ~Q(status=Session.Status.NOT_FOUND)).count(),
            "errors": Session.objects.filter(status=Session.Status.ERROR).count(),
            "dashboard_url": request.build_absolute_uri(reverse("sessions:dashboard")),
            "continuous_watch": _watch_status_snapshot(),
        }
    )
