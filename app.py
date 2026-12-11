"""myAISky - AI Weather & Agent Monitoring Dashboard (FastAPI 백엔드)

실행:  python -m uvicorn app:app --reload --port 8000

환경 변수(모두 선택):
  KMA_SERVICE_KEY   공공데이터포털 기상청 단기예보 API의 일반 인증키(Decoding).
                    없으면 인증키가 필요 없는 Open-Meteo 데이터만 사용한다.
  SKY_LOCATION, SKY_LAT, SKY_LON   지역명과 위경도 (기본: 서울)
  SKY_NX, SKY_NY                   기상청 격자 좌표 (기본: 서울 60, 127)
"""

import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent  # 어느 폴더에서 실행해도 경로가 깨지지 않도록 절대 경로 사용
KST = timezone(timedelta(hours=9))

LOCATION = os.getenv("SKY_LOCATION", "서울")
LAT = float(os.getenv("SKY_LAT", "37.5665"))
LON = float(os.getenv("SKY_LON", "126.9780"))
NX = int(os.getenv("SKY_NX", "60"))
NY = int(os.getenv("SKY_NY", "127"))
KMA_SERVICE_KEY = os.getenv("KMA_SERVICE_KEY", "").strip()

KMA_URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_SECONDS = 300
TIMEOUT = 8

# 기상청 강수형태(PTY) 코드
KMA_PTY = {"1": "비", "2": "비/눈", "3": "눈", "5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림"}
# Open-Meteo WMO 날씨 코드
WMO = {
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "서리 안개",
    51: "약한 이슬비", 53: "이슬비", 55: "강한 이슬비", 56: "어는 이슬비", 57: "어는 이슬비",
    61: "약한 비", 63: "비", 65: "강한 비", 66: "어는 비", 67: "어는 비",
    71: "약한 눈", 73: "눈", 75: "강한 눈", 77: "싸락눈",
    80: "약한 소나기", 81: "소나기", 82: "강한 소나기", 85: "약한 눈 소나기", 86: "강한 눈 소나기",
    95: "뇌우", 96: "우박 동반 뇌우", 99: "우박 동반 뇌우",
}


# ---------------------------------------------------------------- 응답 모델
class TrendPoint(BaseModel):
    time: str
    temperature: float
    forecast: bool


class Weather(BaseModel):
    location: str
    source: str
    condition: str
    temperature: float
    feels_like: float | None = None
    humidity: float | None = None
    wind_speed: float | None = None
    observed_at: str
    fetched_at: str
    stale: bool = False  # True: 갱신에 실패해 이전 데이터를 보여 주는 상태
    trend: list[TrendPoint] = []


class LogEntry(BaseModel):
    time: str
    level: str
    agent: str
    message: str


class Report(BaseModel):
    filename: str
    content: str


class WeatherUnavailable(Exception):
    pass


# ---------------------------------------------------------------- 에이전트 로그
logs: deque[LogEntry] = deque(maxlen=100)


def now_kst() -> datetime:
    return datetime.now(KST)


def add_log(level: str, agent: str, message: str) -> None:
    logs.append(LogEntry(time=now_kst().strftime("%H:%M:%S"), level=level, agent=agent, message=message))


# ---------------------------------------------------------------- 날씨 데이터
def fetch_kma() -> dict:
    """기상청 초단기실황 API에서 현재 기온·습도·풍속·강수형태를 가져온다."""
    # 매시 정각 자료는 약 10분 뒤 제공되므로 15분 여유를 둔다.
    base = now_kst() - timedelta(minutes=15)
    res = requests.get(
        KMA_URL,
        params={
            "serviceKey": KMA_SERVICE_KEY, "pageNo": 1, "numOfRows": 100, "dataType": "JSON",
            "base_date": base.strftime("%Y%m%d"), "base_time": base.strftime("%H00"),
            "nx": NX, "ny": NY,
        },
        timeout=TIMEOUT,
    )
    res.raise_for_status()
    body = res.json()["response"]
    if body["header"]["resultCode"] != "00":
        raise ValueError(f"기상청 오류 코드 {body['header']['resultCode']}")
    values = {i["category"]: i["obsrValue"] for i in body["body"]["items"]["item"]}

    def number(category: str) -> float | None:
        value = float(values[category]) if category in values else None
        return None if value is None or abs(value) >= 900 else value  # ±900 이상은 결측값

    temperature = number("T1H")
    if temperature is None:
        raise ValueError("기상청 기온 결측")
    return {
        "source": "기상청 초단기실황",
        "condition": KMA_PTY.get(values.get("PTY", "0")),  # 강수가 없으면 None
        "temperature": temperature,
        "humidity": number("REH"),
        "wind_speed": number("WSD"),
        "observed_at": base.strftime("%Y-%m-%dT%H:00"),
    }


def fetch_open_meteo() -> dict:
    """Open-Meteo(인증키 불필요)에서 현재 날씨와 전후 12시간 기온을 가져온다."""
    res = requests.get(
        OPEN_METEO_URL,
        params={
            "latitude": LAT, "longitude": LON, "timezone": "Asia/Seoul", "wind_speed_unit": "ms",
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
            "hourly": "temperature_2m", "past_hours": 12, "forecast_hours": 13,
        },
        timeout=TIMEOUT,
    )
    res.raise_for_status()
    data = res.json()
    cur, hourly = data["current"], data["hourly"]
    return {
        "source": "Open-Meteo",
        "condition": WMO.get(cur["weather_code"], "정보 없음"),
        "temperature": cur["temperature_2m"],
        "feels_like": cur["apparent_temperature"],
        "humidity": cur["relative_humidity_2m"],
        "wind_speed": cur["wind_speed_10m"],
        "observed_at": cur["time"],
        "trend": [
            {"time": t, "temperature": v, "forecast": t > cur["time"]}
            for t, v in zip(hourly["time"], hourly["temperature_2m"])
            if v is not None
        ],
    }


def collect_weather() -> Weather:
    """Open-Meteo를 바탕으로 하고, 인증키가 있으면 기상청 실황값으로 덮어쓴다."""
    sources = [("Open-Meteo", fetch_open_meteo)]
    if KMA_SERVICE_KEY:
        sources.append(("기상청", fetch_kma))

    merged: dict = {}
    for name, fetch in sources:
        try:
            result = fetch()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            # 예외 메시지에는 인증키가 든 URL이 포함될 수 있어 종류만 기록한다.
            add_log("ERROR", "WeatherAgent", f"{name} 수집 실패 ({type(exc).__name__})")
            continue
        merged.update({k: v for k, v in result.items() if v is not None})

    if not merged:
        raise WeatherUnavailable
    merged.setdefault("condition", "강수 없음")
    return Weather(location=LOCATION, fetched_at=now_kst().isoformat(timespec="seconds"), **merged)


_lock = threading.Lock()
_cached: Weather | None = None
_cached_at = 0.0


def get_weather(force: bool = False) -> Weather:
    global _cached, _cached_at
    with _lock:
        if _cached and not force and time.monotonic() - _cached_at < CACHE_SECONDS:
            return _cached
        try:
            weather = collect_weather()
        except WeatherUnavailable:
            if _cached is None:
                raise HTTPException(503, "날씨 데이터를 가져올 수 없습니다. 네트워크 연결을 확인하세요.")
            add_log("WARN", "WeatherAgent", "갱신 실패, 이전 데이터를 유지합니다")
            return _cached.model_copy(update={"stale": True})
        _cached, _cached_at = weather, time.monotonic()
        add_log("INFO", "WeatherAgent",
                f"{weather.location} {weather.temperature}°C, {weather.condition} 수집 ({weather.source})")
        return weather


# ---------------------------------------------------------------- 앱과 엔드포인트
class HideLogPolling(logging.Filter):
    """화면이 5초마다 호출하는 /api/logs는 터미널 접속 로그에서 숨긴다."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/api/logs" not in record.getMessage()


logging.getLogger("uvicorn.access").addFilter(HideLogPolling())

app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard")
app.mount("/images", StaticFiles(directory=BASE_DIR / "images"), name="images")
add_log("INFO", "System", "myAISky 서버 시작")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(BASE_DIR / "templates" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/weather")
def api_weather() -> Weather:
    """현재 기상 데이터 (5분 캐시)"""
    return get_weather()


@app.post("/api/sync")
def api_sync() -> Weather:
    """캐시를 무시하고 즉시 다시 수집"""
    add_log("INFO", "ControlPanel", "수동 데이터 동기화 요청")
    return get_weather(force=True)


@app.get("/api/logs")
def api_logs() -> list[LogEntry]:
    return list(logs)


@app.post("/api/report")
def api_report() -> Report:
    """현재 날씨를 요약한 마크다운 리포트 생성"""
    w = get_weather()
    now = now_kst()

    def show(value: float | None, unit: str) -> str:
        return "-" if value is None else f"{value}{unit}"

    lines = [
        f"# myAISky 기상 리포트 - {w.location}", "",
        f"- 생성: {now:%Y-%m-%d %H:%M} KST",
        f"- 기준: {w.observed_at.replace('T', ' ')} ({w.source})",
        *(["- 주의: 갱신에 실패해 이전 데이터로 작성됨"] if w.stale else []),
        "", "| 항목 | 값 |", "|---|---|",
        f"| 상태 | {w.condition} |",
        f"| 기온 | {w.temperature}°C |",
        f"| 체감 온도 | {show(w.feels_like, '°C')} |",
        f"| 습도 | {show(w.humidity, '%')} |",
        f"| 풍속 | {show(w.wind_speed, ' m/s')} |",
    ]
    if w.trend:
        low = min(w.trend, key=lambda p: p.temperature)
        high = max(w.trend, key=lambda p: p.temperature)
        lines += ["", "## 전후 12시간 기온", "",
                  f"- 최저 {low.temperature}°C ({low.time.replace('T', ' ')})",
                  f"- 최고 {high.temperature}°C ({high.time.replace('T', ' ')})"]
    add_log("INFO", "ReportAgent", "기상 리포트 생성 완료")
    return Report(filename=f"myAISky_report_{now:%Y%m%d_%H%M}.md", content="\n".join(lines) + "\n")


if __name__ == "__main__":
    import uvicorn

    print("[myAISky] 대시보드  http://127.0.0.1:8000")
    print("[myAISky] 로컬      python -m uvicorn app:app --reload --port 8000")
    print("[myAISky] 샌드박스  python -m uvicorn app:app --host 0.0.0.0 --port 8000")
    uvicorn.run(app, host="127.0.0.1", port=8000)
