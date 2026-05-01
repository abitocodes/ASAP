# ASAP 시청 관리

Django와 SQLite로 SharePoint/OneDrive 동영상 목록과 시청 상태를 관리하는 로컬 프로그램입니다.

## 실행

```powershell
.\.venv\Scripts\python manage.py runserver
```

브라우저에서 `http://127.0.0.1:8000/`을 엽니다.

## 초기 설정

Playwright 브라우저가 없다면 한 번만 설치합니다.

```powershell
.\.venv\Scripts\python -m playwright install chromium
```

SharePoint 동기화와 동영상 시청 자동화는 사용자가 직접 Microsoft 로그인을 완료한 visible 브라우저 세션을 재사용합니다. 처음 동기화 또는 시청 자동화를 실행하면 Chromium 창이 열리고, 필요한 경우 그 창에서 로그인하면 됩니다.

## 관리 명령

```powershell
.\.venv\Scripts\python manage.py seed_initial_sessions
.\.venv\Scripts\python manage.py sync_sharepoint
.\.venv\Scripts\python manage.py watch_next
```

## 상태 기록

초기 세션 데이터는 `seed_initial_sessions` 명령으로 SQLite에 삽입합니다. Django 화면은 SQLite의 `watch_completed`, `completed_at`, `completion_screenshot_path` 값을 표시합니다.