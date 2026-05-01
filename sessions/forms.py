from django import forms
from django.conf import settings


class SharePointSyncForm(forms.Form):
    folder_url = forms.URLField(
        label="SharePoint 폴더 URL",
        initial=settings.WATCH_TRACKER["DEFAULT_SHAREPOINT_URL"],
        widget=forms.Textarea(attrs={"class": "input", "rows": 4}),
    )
    login_wait_minutes = forms.IntegerField(
        label="로그인 대기 시간(분)",
        min_value=1,
        max_value=60,
        initial=10,
        widget=forms.NumberInput(attrs={"class": "input"}),
        help_text="Microsoft 로그인이 필요하면 이 시간 동안 브라우저 창을 닫지 않고 기다립니다.",
    )


class WatchForm(forms.Form):
    max_wait_minutes = forms.IntegerField(
        label="최대 대기 시간(분)",
        min_value=1,
        initial=360,
        widget=forms.NumberInput(attrs={"class": "input"}),
    )
