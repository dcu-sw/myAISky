"""대시보드에 표시되는 에이전트 로그 (메모리, 최근 100건)"""

from collections import deque
from datetime import datetime, timedelta, timezone

from backend.models import LogEntry

KST = timezone(timedelta(hours=9))

logs: deque[LogEntry] = deque(maxlen=100)


def now_kst() -> datetime:
    return datetime.now(KST)


def add_log(level: str, agent: str, message: str) -> None:
    logs.append(LogEntry(time=now_kst().strftime("%H:%M:%S"), level=level, agent=agent, message=message))
