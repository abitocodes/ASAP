import logging


class SuppressSuccessfulStatusPollLog(logging.Filter):
    """개발 서버 콘솔에서 대시보드 상태 폴링(성공 응답) 로그를 숨깁니다."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if '"GET /api/status/ HTTP/1.1"' not in msg:
            return True
        if '" 200 ' in msg:
            return False
        return True
