"""기능 테스트: 요구사항대로 동작하는가"""

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import requests

from backend import agent_log, database, weather
from conftest import kma_body, kma_forecast

pytestmark = pytest.mark.functional
ROOT = Path(__file__).resolve().parent.parent
SOURCE = "Korea Meteorological Administration (KMA)"


# ---- 화면
@pytest.mark.parametrize("text", [
    "myAISky", "AI Weather &amp; Agent Monitoring Dashboard", "24/7 Sandbox Active",
    "온도 트렌드", "AI 에이전트 실시간 로그", "Manual Control Panel", "데이터 동기화", "리포트 생성",
])
def test_func01_dashboard_shows_required_text(client, text):
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert text in res.text


def test_func02_dashboard_assets_exist(client):
    paths = re.findall(r'(?:href|src)="(/[^"]+)"', client.get("/").text)
    assert len(paths) >= 2
    for path in paths + ["/static/images/sky.jpg"]:
        assert client.get(path).status_code == 200, path


def test_func03_background_style(client):
    css = client.get("/static/css/style.css").text
    for rule in ['url("../images/sky.jpg")', "background-size:cover",
                 "background-position:center", "background-attachment:fixed"]:
        assert rule in css


def test_func04_weather_json(client):
    body = client.get("/api/weather").json()
    assert (body["temperature"], body["condition"], body["humidity"]) == (4.1, "맑음", 89)
    assert body["source"] == SOURCE
    assert body["stale"] is False


def test_func05_trend_joins_past_now_and_forecast(client, upstream):
    upstream.hourly = {"0900": kma_body(T1H="2.1"), "0700": kma_body(code="03")}  # 07시는 자료 없음
    trend = client.get("/api/weather").json()["trend"]
    assert [(p["time"][11:], p["temperature"], p["forecast"]) for p in trend] == [
        ("04:00", 4.1, False), ("05:00", 4.1, False), ("06:00", 4.1, False), ("08:00", 4.1, False),
        ("09:00", 2.1, False), ("10:00", 4.1, False), ("11:00", 6, True), ("12:00", 7, True)]


def test_func06_missing_key_is_explained(client, upstream, monkeypatch):
    monkeypatch.setattr(weather, "KMA_SERVICE_KEY", "")
    res = client.get("/api/weather")
    assert res.status_code == 503
    assert "KMA_SERVICE_KEY" in res.json()["detail"]
    assert upstream.calls == []


def test_func07_open_meteo_is_fully_removed(client):
    files = [*(ROOT / "backend").glob("*.py"), *(ROOT / "frontend").rglob("*.html"), *(ROOT / "frontend").rglob("*.js")]
    assert len(files) >= 7
    for file in files:
        assert not re.search("open.?meteo", file.read_text(encoding="utf-8"), re.I), file


@pytest.mark.parametrize("failure", [
    requests.Timeout("t"), kma_body(code="30"), kma_body(T1H="-999"), {"unexpected": 1},
], ids=["timeout", "error-code", "missing-value", "bad-json"])
def test_func08_kma_failure_is_not_stored(client, upstream, failure):
    upstream.kma = failure
    assert client.get("/api/weather").status_code == 503
    assert client.post("/api/weather/logs").status_code == 503
    assert client.get("/api/weather/logs").json() == []


@pytest.mark.parametrize("month, temperature, humidity, wind, expected", [
    (12, -10, 50, 5, -17.4),   # 겨울: 바람이 강하면 더 춥게
    (12, 5, 50, 1.0, 5),       # 겨울: 바람이 약하면 기온 그대로
    (12, 15, 50, 5, 15),       # 겨울: 10도 초과면 기온 그대로
    (12, 5, 50, None, None),   # 풍속 결측
    (8, 33, 60, 1, 33.4),      # 여름: 습도 반영
    (8, 33, None, 1, None),    # 습도 결측
])
def test_func09_feels_like_uses_kma_formula(month, temperature, humidity, wind, expected):
    result = weather.feels_like(temperature, humidity, wind, month)
    assert result == (expected if expected is None else pytest.approx(expected, abs=0.11))


@pytest.mark.parametrize("now, date, hour", [
    ((2026, 12, 11, 10, 14), "20261211", "0900"),
    ((2026, 12, 11, 10, 15), "20261211", "1000"),
    ((2027, 1, 1, 0, 14), "20261231", "2300"),
], ids=["before-publish", "after-publish", "new-year"])
def test_func10_kma_base_time(monkeypatch, upstream, now, date, hour):
    monkeypatch.setattr(weather, "now_kst", lambda: datetime(*now, tzinfo=agent_log.KST))
    weather.fetch_kma()
    params = upstream.calls[0][1]["params"]
    assert (params["base_date"], params["base_time"]) == (date, hour)


def test_func11_sync_ignores_cache(client, upstream):
    client.get("/api/weather")
    upstream.kma = kma_body(T1H="9.9")
    assert client.get("/api/weather").json()["temperature"] == 4.1
    assert client.post("/api/sync").json()["temperature"] == 9.9


# ---- SQLite
def test_func12_db_is_created_with_required_columns(client):
    conn = sqlite3.connect(database.DB_PATH)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(weather_logs)")]
    conn.close()
    assert columns == ["id", "temperature", "condition", "timestamp"]


def test_func13_collection_is_stored_once(client):
    client.get("/api/weather")
    client.get("/api/weather")  # 캐시 응답은 적재하지 않는다
    rows = client.get("/api/weather/logs").json()
    assert len(rows) == 1
    assert (rows[0]["temperature"], rows[0]["condition"]) == (4.1, "맑음")
    assert datetime.fromisoformat(rows[0]["timestamp"]).utcoffset().total_seconds() == 9 * 3600


def test_func14_post_returns_stored_row(client):
    res = client.post("/api/weather/logs")
    assert res.status_code == 201
    assert client.get("/api/weather/logs").json() == [res.json()]


def test_func15_logs_are_paged_newest_first(client):
    for i in range(5):
        database.save(i, "맑음", f"t{i}")
    ids = lambda q: [r["id"] for r in client.get("/api/weather/logs" + q).json()]
    assert ids("") == [5, 4, 3, 2, 1]
    assert ids("?limit=2&offset=1") == [4, 3]
    assert ids("?offset=99") == []


def test_func16_rows_survive_restart(client):
    database.save(1.0, "맑음", "t")
    database.init()
    assert len(database.find(10, 0)) == 1


def test_func17_failed_collection_is_not_stored(client, upstream):
    upstream.down()
    assert client.post("/api/weather/logs").status_code == 503
    assert client.get("/api/weather/logs").json() == []


def test_func20_stale_data_is_not_stored(client, upstream):
    client.get("/api/weather")
    upstream.down()
    assert client.post("/api/weather/logs").status_code == 503
    assert len(client.get("/api/weather/logs").json()) == 1


def test_func18_report(client, upstream):
    upstream.hourly = {"0900": kma_body(T1H="2.1")}
    body = client.post("/api/report").json()
    assert re.fullmatch(r"myAISky_report_\d{8}_\d{4}\.md", body["filename"])
    for text in [SOURCE, "| 기온 | 4.1°C |", "최저 2.1°C", "최고 7.0°C"]:
        assert text in body["content"]


def test_func19_agent_log_records_actions(client):
    client.post("/api/sync")
    agents = [entry["agent"] for entry in client.get("/api/logs").json()]
    assert {"System", "ControlPanel", "WeatherAgent", "Database"} <= set(agents)


# ---- 기상청 연동
def test_func21_kma_request_parameters(upstream):
    weather.fetch_kma()
    for _, kwargs in upstream.calls:
        params = kwargs["params"]
        assert (params["nx"], params["ny"]) == (55, 127)
        assert params["serviceKey"] == "SECRET-KMA-KEY"
        assert params["dataType"] == "JSON"


@pytest.mark.parametrize("endpoint", [
    "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0",
    "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/",
    "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0",
    " https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst ",
], ids=["plain", "trailing-slash", "http", "full-path"])
def test_func22_endpoint_setting_is_normalized(endpoint):
    assert weather.kma_url(endpoint, "getUltraSrtNcst") == (
        "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst")


@pytest.mark.parametrize("sky, expected", [("1", "맑음"), ("3", "구름 많음"), ("4", "흐림")])
def test_func23_sky_comes_from_nearest_forecast(client, upstream, sky, expected):
    upstream.forecast = kma_forecast(sky, "1", "4")
    for time, value in [("0900", "1"), ("0900", "4")]:  # 이미 지난 시각의 예보는 쓰지 않는다
        upstream.forecast["response"]["body"]["items"]["item"].append(
            {"category": "SKY", "fcstDate": "20261211", "fcstTime": time, "fcstValue": value})
    assert client.get("/api/weather").json()["condition"] == expected


@pytest.mark.parametrize("pty, expected", [
    ("1", "비"), ("2", "비/눈"), ("3", "눈"), ("5", "빗방울"), ("6", "빗방울/눈날림"), ("7", "눈날림"),
])
def test_func24_precipitation_overrides_sky(client, upstream, pty, expected):
    upstream.kma = kma_body(PTY=pty, RN1="2.5")
    body = client.get("/api/weather").json()
    assert (body["condition"], body["precipitation"]) == (expected, 2.5)


def test_func25_forecast_failure_keeps_observation(client, upstream):
    upstream.forecast = requests.Timeout("t")
    body = client.get("/api/weather").json()
    assert (body["temperature"], body["condition"]) == (4.1, "강수 없음")


def test_func26_unpublished_hour_uses_previous_hour(upstream):
    upstream.hourly = {"1000": kma_body(code="03")}
    assert weather.fetch_kma()["observed_at"] == "2026-12-11T09:00"


def test_func27_kma_data_is_stored(client):
    body = client.get("/api/weather").json()
    row = client.get("/api/weather/logs").json()[0]
    assert body["source"] == SOURCE
    assert (row["temperature"], row["condition"], row["timestamp"]) == (4.1, "맑음", body["fetched_at"])


@pytest.mark.parametrize("id", ["icon", "temperature", "condition", "precipitation"])
def test_func28_dashboard_has_weather_hero(client, id):
    assert f'id="{id}"' in client.get("/").text


# ---- 데이터/그래프 화면 전환
def test_func29_data_view_is_default(client):
    html = client.get("/").text
    assert re.search(r'<button[^>]*id="show-data"[^>]*aria-pressed="true"[^>]*>데이터</button>', html)
    assert re.search(r'<button[^>]*id="show-graph"[^>]*aria-pressed="false"[^>]*>그래프</button>', html)
    assert re.search(r'<div id="view-data">', html)
    assert re.search(r'<div id="view-graph" hidden>', html)


def test_func30_data_view_lists_fields_in_order(client):
    view = re.search(r'<div id="view-data">.*?</dl>', client.get("/").text, re.S).group()
    assert re.findall(r"<dt>(.*?)</dt>", view) == [
        "위치", "현재 온도", "체감 온도", "습도", "풍속", "날씨", "마지막 업데이트", "데이터 소스"]


# ---- 데이터 출처 표시
def test_func31_agent_log_shows_kma_source(client):
    client.get("/api/weather")
    messages = [e["message"] for e in client.get("/api/logs").json() if e["agent"] == "WeatherAgent"]
    assert any(SOURCE in m for m in messages)


def test_func32_past_observations_are_fetched_once(client, upstream):
    client.get("/api/weather")
    first = len(upstream.calls)
    client.post("/api/sync")
    assert first == 8                          # 현재 1 + 지난 6시간 + 예보 1
    assert len(upstream.calls) - first == 2    # 현재 1 + 예보 1


# ---- 기상청 장애 대응
def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} for url: https://x/?serviceKey=SECRET-KMA-KEY", response=response)


def xml_response(code):
    """HTTP 200으로 오는 공공데이터포털의 XML 오류"""
    response = requests.Response()
    response.status_code = 200
    response._content = (
        "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
        f"<returnReasonCode>{code}</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>").encode()
    return response


def fail_kma(monkeypatch, upstream, failure):
    if isinstance(failure, requests.Response):
        monkeypatch.setattr(requests, "get", lambda url, **kwargs: failure)
    else:
        upstream.kma = failure


def save_record(**age):
    """현재 시각보다 age만큼 앞선 기록을 DB에 넣고 그 시각을 돌려준다."""
    at = (weather.now_kst() - timedelta(**age)).isoformat(timespec="seconds")
    database.save(3.3, "흐림", at)
    return at


def failure_logs(client):
    return [e["message"] for e in client.get("/api/logs").json() if "수집 실패" in e["message"]]


@pytest.mark.parametrize("failure, label, advice", [
    (http_error(401), "HTTP 401", "인증키·활용신청 확인"),
    (http_error(403), "HTTP 403", "인증키·활용신청 확인"),
    *[(kma_body(code=c), f"기상청 코드 {c}", "인증키·활용신청 확인") for c in ("20", "30", "31", "32")],
    (xml_response("30"), "기상청 코드 30", "인증키·활용신청 확인"),
    (http_error(429), "HTTP 429", "호출 한도 초과"),
    (kma_body(code="22"), "기상청 코드 22", "호출 한도 초과"),
    (xml_response("22"), "기상청 코드 22", "호출 한도 초과"),
])
def test_func33_failure_log_explains_cause(client, upstream, monkeypatch, failure, label, advice):
    fail_kma(monkeypatch, upstream, failure)
    assert client.get("/api/weather").status_code == 503
    [message] = failure_logs(client)
    assert label in message and advice in message


@pytest.mark.parametrize("failure, label", [
    (http_error(500), "(HTTP 500)"), (kma_body(code="01"), "(기상청 코드 01)"),
    (kma_body(code="03"), "(기상청 코드 03)"), (xml_response("04"), "(기상청 코드 04)"),
    (requests.Timeout("t"), "(Timeout)"), (requests.HTTPError("no response"), "(HTTPError)"),
    (xml_response("00"), "(JSONDecodeError)"),
])
def test_func34_temporary_failure_log_has_no_key_advice(client, upstream, monkeypatch, failure, label):
    fail_kma(monkeypatch, upstream, failure)
    client.get("/api/weather")
    [message] = failure_logs(client)
    assert message.endswith(label)


@pytest.mark.parametrize("failure", [
    http_error(403), http_error(401), http_error(429), kma_body(code="30"), xml_response("30"), requests.Timeout("t"),
], ids=["403", "401", "429", "code-30", "xml-30", "timeout"])
def test_func35_restart_uses_recent_db_record(client, upstream, monkeypatch, failure):
    at = save_record(hours=2, minutes=5)
    fail_kma(monkeypatch, upstream, failure)
    res = client.get("/api/weather")
    assert res.status_code == 200
    body = res.json()
    assert (body["temperature"], body["condition"], body["stale"]) == (3.3, "흐림", True)
    assert (body["fetched_at"], body["observed_at"]) == (at, at[:16])
    for field in ["feels_like", "humidity", "wind_speed", "precipitation"]:
        assert body[field] is None, field
    assert body["trend"] == []


@pytest.mark.parametrize("age, status", [({"hours": 6}, 200), ({"hours": 6, "seconds": 1}, 503)])
def test_func36_db_fallback_is_limited_to_six_hours(client, upstream, age, status):
    save_record(**age)
    upstream.down()
    assert client.get("/api/weather").status_code == status


def test_func37_db_fallback_is_not_stored_or_cached(client, upstream):
    save_record(hours=1)
    upstream.down()
    for _ in range(2):
        assert client.get("/api/weather").json()["stale"] is True
    assert client.post("/api/weather/logs").status_code == 503
    assert len(database.find(10, 0)) == 1
    assert weather._cached is None


def test_func38_report_from_db_fallback(client, upstream):
    save_record(hours=1)
    upstream.down()
    content = client.post("/api/report").json()["content"]
    for text in ["이전 데이터로 작성됨", "- 기준: 2026-12-11 09:20 (", "| 기온 | 3.3°C |", "| 습도 | - |"]:
        assert text in content


def test_func39_db_fallback_time_is_shown_in_kst(client, upstream):
    database.save(3.3, "흐림", "2026-12-11T00:20:00+00:00")
    upstream.down()
    body = client.get("/api/weather").json()
    assert body["fetched_at"] == "2026-12-11T09:20:00+09:00"
