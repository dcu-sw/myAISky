"""API 응답 모델"""

from typing import Annotated

from pydantic import BaseModel, Field

# 센서 오류값(9999, NaN 등)을 걸러내는 기온 범위
Temperature = Annotated[float, Field(ge=-90, le=60, allow_inf_nan=False)]


class TrendPoint(BaseModel):
    time: str
    temperature: Temperature
    forecast: bool


class Weather(BaseModel):
    location: str
    source: str
    condition: str
    temperature: Temperature
    feels_like: float | None = None
    humidity: float | None = None
    wind_speed: float | None = None
    precipitation: float | None = None  # 최근 1시간 강수량(mm)
    observed_at: str
    fetched_at: str
    stale: bool = False  # True: 갱신에 실패해 이전 데이터를 보여 주는 상태
    log_id: int | None = None  # SQLite에 적재된 행 번호
    trend: list[TrendPoint] = []


class LogEntry(BaseModel):
    time: str
    level: str
    agent: str
    message: str


class Report(BaseModel):
    filename: str
    content: str


class WeatherLog(BaseModel):
    id: int
    temperature: float
    condition: str
    timestamp: str
