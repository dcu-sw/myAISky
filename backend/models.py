"""API 응답 모델"""

from pydantic import BaseModel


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
