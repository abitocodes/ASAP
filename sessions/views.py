from django.contrib import messages
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import SharePointSyncForm, WatchForm
from .models import Session
from .services.sharepoint_browser import sync_sharepoint_folder, watch_next_uncompleted, watch_session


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
    if form.is_valid():
        try:
            minutes = form.cleaned_data["max_wait_minutes"]
            result = watch_next_uncompleted(max_wait_seconds=minutes * 60)
            if result is None:
                messages.info(request, "시청할 미완료 동영상이 없습니다.")
            elif result.completed:
                messages.success(request, "동영상 시청 완료가 기록되었습니다.")
            else:
                messages.error(request, f"동영상 시청 자동화 실패: {result.error}")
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
        }
    )
