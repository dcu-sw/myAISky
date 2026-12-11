"""공통 준비물. 모든 테스트는 임시 DB와 가짜 외부 API만 사용한다."""

from datetime import datetime

import dotenv
import pytest
import requests

dotenv.load_dotenv = lambda *args, **kwargs: False  # 실제 .env의 키를 테스트에 쓰지 않는다

from fastapi.testclient import TestClient

from backend import agent_log, database, weather
from backend.main import app


def kma_body(code="00", **values):
    values = {"T1H": "4.1", "REH": "89", "WSD": "3.9", "PTY": "0", "RN1": "0"} | values
    items = [{"category": k, "obsrValue": v} for k, v in values.items()]
    return {"response": {"header": {"resultCode": code}, "body": {"items": {"item": items}}}}


def kma_forecast(*sky):
    """11시부터 시간순 하늘 상태와 기온 예보. 응답 순서에 의존하지 않는지 보려고 뒤집어 담는다."""
    items = []
    for i, value in enumerate(sky):
        slot = {"fcstDate": "20261211", "fcstTime": f"{11 + i}00"}
        items += [{"category": "SKY", "fcstValue": value} | slot,
                  {"category": "T1H", "fcstValue": str(6 + i)} | slot]
    return {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items[::-1]}}}}


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class FakeUpstream:
    """requests.get 대역 (기상청). kma/forecast/hourly에 응답 본문이나 예외를 넣는다."""

    def __init__(self):
        self.kma = kma_body()
        self.hourly = {}  # base_time별로 다르게 줄 실황 응답
        self.forecast = kma_forecast("1", "4")
        self.calls = []  # (url, kwargs)
        self.hook = lambda: None  # 호출 중간에 끼워 넣을 동작

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        self.hook()
        if url == weather.KMA_URL:
            result = self.hourly.get(kwargs["params"]["base_time"], self.kma)
        elif url == weather.KMA_FORECAST_URL:
            result = self.forecast
        else:
            raise AssertionError(f"허용되지 않은 외부 호출: {url}")
        if isinstance(result, Exception):
            raise result
        return FakeResponse(result)

    def collections(self):
        """현재 실황(10시)을 수집한 횟수"""
        return sum(url == weather.KMA_URL and kw["params"]["base_time"] == "1000" for url, kw in self.calls)

    def down(self):
        self.kma = self.forecast = requests.ConnectionError("down")


@pytest.fixture
def upstream(monkeypatch):
    fake = FakeUpstream()
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path, upstream):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(weather, "_cached", None)
    monkeypatch.setattr(weather, "_cached_at", 0.0)
    monkeypatch.setattr(weather, "_last_forced", None, raising=False)
    monkeypatch.setattr(weather, "_paused_until", 0.0, raising=False)
    monkeypatch.setattr(weather, "KMA_SERVICE_KEY", "SECRET-KMA-KEY")
    monkeypatch.setattr(weather, "_history", {}, raising=False)
    monkeypatch.setattr(weather, "now_kst", lambda: datetime(2026, 12, 11, 10, 20, tzinfo=agent_log.KST))
    agent_log.logs.clear()


@pytest.fixture
def client():
    # 처리되지 않은 예외도 실제 서버처럼 500 응답으로 받는다.
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def expire_cache():
    def expire():
        weather._cached_at -= weather.CACHE_SECONDS + 1
    return expire
