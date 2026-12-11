"""품질제약 테스트: 신뢰성, 성능, 동시성, 접근성"""

import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from backend import agent_log, database, weather
from conftest import kma_body

pytestmark = pytest.mark.quality


# ---- 신뢰성
def test_qual01_all_sources_down_returns_503(client, upstream):
    upstream.down()
    res = client.get("/api/weather")
    assert res.status_code == 503
    assert "날씨" in res.json()["detail"]


def test_qual02_outage_serves_stale_data(client, upstream, expire_cache):
    client.get("/api/weather")
    upstream.down()
    expire_cache()
    body = client.get("/api/weather").json()
    assert (body["stale"], body["temperature"]) == (True, 4.1)
    assert len(database.find(10, 0)) == 1  # 이전 데이터를 중복 적재하지 않는다


def test_qual03_recovers_after_outage(client, upstream):
    upstream.down()
    client.get("/api/weather")
    upstream.kma = kma_body()
    assert client.get("/api/weather").json()["stale"] is False


@pytest.mark.parametrize("value", [None, "9999", "80", "nan", "inf", "abc"])
def test_qual04_abnormal_temperature_is_rejected(client, upstream, value):
    upstream.kma = kma_body(T1H=value)
    assert client.get("/api/weather").status_code == 503
    assert database.find(10, 0) == []


def test_qual05_db_write_failure_keeps_weather(client, monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "missing" / "x.db")
    assert client.get("/api/weather").status_code == 200
    res = client.post("/api/weather/logs")
    assert res.status_code == 500
    assert res.json()["detail"] == "데이터베이스에 저장하지 못했습니다."


def test_qual06_db_read_failure_returns_503(client, monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "missing" / "x.db")
    res = client.get("/api/weather/logs")
    assert res.status_code == 503
    assert res.json()["detail"]


def test_qual07_failed_write_rolls_back(client):
    with pytest.raises(sqlite3.IntegrityError):
        database.save(None, "맑음", "t")
    with pytest.raises(RuntimeError):
        with database.connect() as conn:
            conn.execute("INSERT INTO weather_logs (temperature, condition, timestamp) VALUES (1, 'a', 't')")
            raise RuntimeError
    assert database.find(10, 0) == []


# ---- 성능과 자원
def test_qual08_every_external_call_has_timeout(client, upstream):
    client.get("/api/weather")
    assert len(upstream.calls) == 8
    assert all(0 < kwargs["timeout"] <= 10 for _, kwargs in upstream.calls)


def test_qual09_cache_prevents_repeat_calls(client, upstream, expire_cache):
    for _ in range(20):
        client.get("/api/weather")
    assert upstream.collections() == 1
    expire_cache()
    client.get("/api/weather")
    assert upstream.collections() == 2


def test_qual10_cached_response_under_200ms(client):
    client.get("/api/weather")
    times = []
    for _ in range(20):
        start = time.perf_counter()
        client.get("/api/weather")
        times.append(time.perf_counter() - start)
    assert sorted(times)[len(times) // 2] < 0.2


def test_qual11_query_10k_rows_under_500ms(client):
    with database.connect() as conn:
        conn.executemany("INSERT INTO weather_logs (temperature, condition, timestamp) VALUES (?, ?, ?)",
                         [(1.0, "맑음", "t")] * 10_000)
    start = time.perf_counter()
    assert len(client.get("/api/weather/logs?limit=500").json()) == 500
    assert time.perf_counter() - start < 0.5


def test_qual12_agent_log_memory_is_bounded():
    for i in range(1000):
        agent_log.add_log("INFO", "T", str(i))
    assert len(agent_log.logs) == 100
    assert agent_log.logs[-1].message == "999"


# ---- 동시성
def test_qual13_concurrent_requests_collect_once(client, upstream):
    upstream.hook = lambda: time.sleep(0.05)
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda _: weather.get_weather().temperature, range(10)))
    assert results == [4.1] * 10
    assert upstream.collections() == 1


def test_qual14_concurrent_writes_are_not_lost(client):
    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(lambda i: database.save(i, "맑음", "t"), range(50)))
    assert len(set(ids)) == len(database.find(500, 0)) == 50


def test_qual15_slow_weather_api_does_not_block_logs(client, upstream):
    started, release = threading.Event(), threading.Event()
    upstream.hook = lambda: (started.set(), release.wait(5))
    with ThreadPoolExecutor(1) as pool:
        slow = pool.submit(client.get, "/api/weather")
        try:
            assert started.wait(5)
            assert client.get("/api/logs").status_code == 200
            assert not slow.done()
        finally:
            release.set()
        assert slow.result().status_code == 200


# ---- 접근성과 반응형
def test_qual16_accessibility_basics(client):
    html = client.get("/").text
    assert '<html lang="ko">' in html
    assert 'name="viewport"' in html
    assert 'role="alert"' in html and 'role="status"' in html


def test_qual17_responsive_and_reduced_motion(client):
    css = client.get("/static/css/style.css").text
    assert re.search(r"@media\s*\(max-width", css)
    assert "prefers-reduced-motion" in css


def test_qual18_js_element_ids_exist_in_html(client):
    ids = set(re.findall(r'id="([^"]+)"', client.get("/").text))
    used = set(re.findall(r'\$\("([^"]+)"\)', client.get("/static/js/app.js").text))
    assert used and used <= ids


# ---- 기상청 장애 중의 신뢰성
def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError("error", response=response)


AUTH_FAILURES = pytest.mark.parametrize("failure", [
    http_error(401), http_error(403), http_error(429), kma_body(code="22"), kma_body(code="30"),
], ids=["401", "403", "429", "code-22", "code-30"])
RECENT = "2026-12-11T09:00:00+09:00"


@pytest.mark.parametrize("temperature, condition, timestamp", [
    (3.3, "흐림", "broken"), (3.3, "흐림", ""), (3.3, "흐림", "2026-12-11T09:00:00"),
    (3.3, "흐림", b"\xff"), (3.3, "흐림", "2026-12-11T10:20:01+09:00"),
    (3.3, "흐림", "9999-12-31T23:59:59-23:59"), (3.3, "흐림", "0001-01-01T00:00:00+23:59"),
    (9999, "흐림", RECENT), (float("inf"), "흐림", RECENT), ("abc", "흐림", RECENT), (3.3, b"\xff", RECENT),
], ids=["broken", "empty", "no-timezone", "blob", "future", "max", "min", "range", "inf", "text", "bad-condition"])
def test_qual19_damaged_record_is_not_used(client, upstream, temperature, condition, timestamp):
    database.save(temperature, condition, timestamp)
    upstream.down()
    assert client.get("/api/weather").status_code == 503


def test_qual20_db_failure_during_outage_returns_503(client, upstream, monkeypatch, tmp_path):
    upstream.down()
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "missing" / "x.db")
    res = client.get("/api/weather")
    assert res.status_code == 503
    assert "기상청" in res.json()["detail"]
    assert [e.message for e in agent_log.logs if e.agent == "Database"] == ["최근 기록 사용 불가 (OperationalError)"]


@AUTH_FAILURES
def test_qual21_auth_failure_pauses_requests_for_60_seconds(client, upstream, failure):
    database.save(3.3, "흐림", RECENT)
    upstream.kma = failure
    assert client.get("/api/weather").json()["stale"] is True
    calls, messages = len(upstream.calls), len(agent_log.logs)
    for _ in range(3):
        assert client.get("/api/weather").json()["temperature"] == 3.3
    assert len(upstream.calls) == calls
    assert len(agent_log.logs) == messages  # 같은 경고를 쌓지 않는다
    weather._paused_until -= 59
    client.get("/api/weather")
    assert len(upstream.calls) == calls
    weather._paused_until -= 1
    upstream.kma = kma_body()
    assert client.get("/api/weather").json()["stale"] is False


def test_qual22_pause_without_fallback_returns_503_quietly(client, upstream, monkeypatch, tmp_path):
    upstream.kma = http_error(403)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "missing" / "x.db")
    client.get("/api/weather")
    calls, messages = len(upstream.calls), len(agent_log.logs)
    for _ in range(3):
        assert client.get("/api/weather").status_code == 503
    assert (len(upstream.calls), len(agent_log.logs)) == (calls, messages)


@pytest.mark.parametrize("failure", [
    requests.Timeout("t"), http_error(500), kma_body(code="01"), requests.HTTPError("no response"),
], ids=["timeout", "500", "code-01", "no-response"])
def test_qual23_temporary_failure_is_retried_at_once(client, upstream, failure):
    upstream.kma = failure
    client.get("/api/weather")
    upstream.kma = kma_body()
    assert client.get("/api/weather").json()["stale"] is False


def test_qual24_manual_sync_ignores_pause_and_success_lifts_it(client, upstream, expire_cache):
    upstream.kma = http_error(403)
    client.get("/api/weather")
    upstream.kma = kma_body()
    assert client.post("/api/sync").json()["stale"] is False
    expire_cache()
    upstream.kma = kma_body(T1H="7.7")
    assert client.get("/api/weather").json()["temperature"] == 7.7


def test_qual25_pause_keeps_valid_cache_and_marks_expired_one_stale(client, upstream, expire_cache):
    client.get("/api/weather")
    upstream.kma = http_error(403)
    assert client.post("/api/sync").json()["stale"] is True
    calls = len(upstream.calls)
    assert client.get("/api/weather").json()["stale"] is False
    expire_cache()
    assert client.get("/api/weather").json()["stale"] is True
    assert len(upstream.calls) == calls
    assert len(database.find(10, 0)) == 1


def test_qual26_failed_manual_sync_keeps_pause(client, upstream):
    upstream.kma = http_error(403)
    client.get("/api/weather")
    upstream.down()
    client.post("/api/sync")
    calls = len(upstream.calls)
    client.get("/api/weather")
    assert len(upstream.calls) == calls


def test_qual27_partial_403_does_not_fail_or_pause(client, upstream, expire_cache):
    upstream.forecast = http_error(403)
    upstream.hourly = {"0900": http_error(403)}
    assert client.get("/api/weather").json()["stale"] is False
    calls = upstream.collections()
    expire_cache()
    assert client.get("/api/weather").json()["stale"] is False
    assert upstream.collections() == calls + 1
