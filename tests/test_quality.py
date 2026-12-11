"""품질제약 테스트: 신뢰성, 성능, 동시성, 접근성"""

import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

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
