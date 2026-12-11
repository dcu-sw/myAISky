"""myAISky - AI Weather & Agent Monitoring Dashboard

실행 (프로젝트 루트에서):  run.bat  또는  python -m uvicorn backend.main:app --reload
"""

import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import database
from backend.agent_log import add_log, logs, now_kst
from backend.models import LogEntry, Report, Weather, WeatherLog
from backend.weather import get_weather

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


class HideLogPolling(logging.Filter):
    """화면이 5초마다 호출하는 /api/logs는 터미널 접속 로그에서 숨긴다."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/api/logs" not in record.getMessage()


logging.getLogger("uvicorn.access").addFilter(HideLogPolling())


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.init()  # DB 파일과 테이블이 없으면 만든다
    add_log("INFO", "System", "myAISky 서버 시작")
    yield


app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.middleware("http")
async def protect(request: Request, call_next):
    """다른 사이트에서 보낸 POST를 막고, 모든 응답에 보안 헤더를 붙인다."""
    site = request.headers.get("sec-fetch-site", "none")  # 최신 브라우저가 자동으로 보내는 값
    if request.method == "POST" and site not in ("same-origin", "none"):
        response = JSONResponse({"detail": "다른 사이트에서 보낸 요청은 허용되지 않습니다."}, 403)
    else:
        response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path not in ("/docs", "/redoc"):  # API 문서 화면은 외부 CDN을 사용한다
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:"
    return response


@app.exception_handler(sqlite3.Error)
def database_error(_: Request, exc: sqlite3.Error) -> JSONResponse:
    add_log("ERROR", "Database", f"조회 실패 ({type(exc).__name__})")
    return JSONResponse({"detail": "데이터베이스를 사용할 수 없습니다."}, 503)


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/weather")
def api_weather() -> Weather:
    """현재 기상 데이터 (5분 캐시)"""
    return get_weather()


@app.post("/api/sync")
def api_sync() -> Weather:
    """캐시를 무시하고 즉시 다시 수집해 DB에 적재"""
    add_log("INFO", "ControlPanel", "수동 데이터 동기화 요청")
    return get_weather(force=True)


@app.post("/api/weather/logs", status_code=201)
def api_create_weather_log() -> WeatherLog:
    """현재 날씨를 새로 수집해 DB에 적재하고, 저장된 행을 반환"""
    weather = get_weather(force=True)
    if weather.stale:
        raise HTTPException(503, "최신 날씨를 가져오지 못해 적재하지 않았습니다.")
    if weather.log_id is None:
        raise HTTPException(500, "데이터베이스에 저장하지 못했습니다.")
    return WeatherLog(id=weather.log_id, temperature=weather.temperature,
                      condition=weather.condition, timestamp=weather.fetched_at)


@app.get("/api/weather/logs")
def api_weather_logs(
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000_000)] = 0,
) -> list[WeatherLog]:
    """적재된 기상 기록 (최신순)"""
    return [WeatherLog(**row) for row in database.find(limit, offset)]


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
        lines += ["", "## 전후 6시간 기온", "",
                  f"- 최저 {low.temperature}°C ({low.time.replace('T', ' ')})",
                  f"- 최고 {high.temperature}°C ({high.time.replace('T', ' ')})"]
    add_log("INFO", "ReportAgent", "기상 리포트 생성 완료")
    return Report(filename=f"myAISky_report_{now:%Y%m%d_%H%M}.md", content="\n".join(lines) + "\n")
