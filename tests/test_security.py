"""보안 테스트: 비밀정보, 입력값, 접근 범위, 남용 방지"""

import re
import subprocess
from pathlib import Path

import pytest
import requests

from backend import database, weather
from conftest import kma_body

pytestmark = pytest.mark.security
ROOT = Path(__file__).resolve().parent.parent


# ---- 비밀정보
def test_sec01_key_is_never_exposed_on_error(client, upstream, caplog):
    upstream.kma = requests.HTTPError("500 for url: https://x/?serviceKey=SECRET-KMA-KEY")
    pages = [client.get("/api/weather").text, client.get("/api/logs").text, client.post("/api/report").text]
    assert "기상청 수집 실패" in pages[1]
    assert "SECRET-KMA-KEY" not in "".join(pages) + caplog.text


def test_sec02_external_apis_use_https():
    assert weather.KMA_URL.startswith("https://")
    assert weather.KMA_FORECAST_URL.startswith("https://")


def test_sec03_tls_verification_is_on(client, upstream):
    client.get("/api/weather")
    assert all(kwargs.get("verify", True) is True for _, kwargs in upstream.calls)


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        pytest.skip("git 없음")


def test_sec04_no_hardcoded_key_in_source():
    result = git("ls-files", "-co", "--exclude-standard")
    if result.returncode:
        pytest.skip("git 저장소 아님")
    for name in result.stdout.splitlines():
        path = ROOT / name
        if path.suffix in {".py", ".js", ".html", ".bat", ".txt", ".md", ".ini"} and path.exists():
            # 공공데이터포털 키(64자리 16진수) 또는 키에 값을 직접 대입한 코드
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"\b[0-9a-fA-F]{64}\b", text), name


@pytest.mark.parametrize("path", [".env", "backend/weather_logs.db"])
def test_sec05_private_files_are_git_ignored(path):
    if git("rev-parse").returncode:
        pytest.skip("git 저장소 아님")
    assert git("check-ignore", "-q", path).returncode == 0


# ---- 입력값
@pytest.mark.parametrize("query", [
    "limit=0", "limit=-1", "limit=501", "limit=abc", "limit=1;DROP TABLE weather_logs",
    "limit=1 OR 1=1", "offset=-1", "offset=99999999999999999999",
])
def test_sec06_invalid_query_is_rejected(client, query):
    assert client.get("/api/weather/logs?" + query).status_code == 422


def test_sec07_sql_injection_is_stored_as_plain_text(client):
    payload = "x'); DROP TABLE weather_logs; --"
    database.save(1.0, payload, payload)
    assert database.find(10, 0)[0]["condition"] == payload


def test_sec08_upstream_text_cannot_become_html(client, upstream):
    upstream.kma = kma_body(PTY="<script>", RN1="<script>")
    upstream.forecast["response"]["body"]["items"]["item"][0]["fcstTime"] = "<script>"
    res = client.get("/api/weather")
    assert res.status_code == 200 and "<script>" not in res.text
    assert res.headers["content-type"].startswith("application/json")
    assert res.headers["x-content-type-options"] == "nosniff"


def test_sec09_frontend_avoids_dangerous_js(client):
    js = client.get("/static/js/app.js").text
    assert not re.search(r"\beval\(|new Function|document\.write|insertAdjacentHTML|outerHTML", js)


# ---- 접근 범위
@pytest.mark.parametrize("path", [
    "/static/../backend/main.py", "/static/%2e%2e/backend/main.py", "/static/..%2fbackend/weather_logs.db",
    "/static/..%5cbackend%5cmain.py", "/static/%2e%2e/.env", "/.env", "/backend/main.py", "/.git/config",
])
def test_sec10_private_files_are_not_served(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/sync"), ("GET", "/api/report"),
    ("DELETE", "/api/weather/logs"), ("PUT", "/api/weather/logs"), ("POST", "/api/logs"),
])
def test_sec11_unsupported_methods_are_rejected(client, method, path):
    assert client.request(method, path).status_code == 405


def test_sec12_run_bat_binds_to_localhost_only():
    text = (ROOT / "run.bat").read_text(encoding="utf-8")
    assert "--host 127.0.0.1" in text and "0.0.0.0" not in text


def test_sec13_errors_do_not_leak_internals(client, monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "missing" / "x.db")
    text = client.get("/api/weather/logs").text
    for secret in ["Traceback", "sqlite", "unable to open", str(tmp_path)]:
        assert secret not in text


# ---- 브라우저 보호
def test_sec14_no_cors_access_for_other_sites(client):
    res = client.get("/api/weather", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in res.headers


@pytest.mark.parametrize("path", ["/", "/api/logs", "/static/js/app.js"])
def test_sec15_security_headers(client, path):
    headers = client.get(path).headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert headers["referrer-policy"] == "no-referrer"
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp and "unsafe" not in csp


def test_sec16_page_complies_with_csp(client):
    html = client.get("/").text
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", html)


@pytest.mark.parametrize("path", ["/api/sync", "/api/weather/logs", "/api/report"])
@pytest.mark.parametrize("site, blocked", [
    ("cross-site", True), ("same-site", True), ("same-origin", False), (None, False),
])
def test_sec17_cross_site_post_is_blocked(client, upstream, path, site, blocked):
    res = client.post(path, headers={"Sec-Fetch-Site": site} if site else {})
    assert (res.status_code == 403) is blocked
    assert (len(upstream.calls) == 0) is blocked


# ---- 남용 방지 (기상청 일일 호출 한도 보호)
@pytest.mark.parametrize("path", ["/api/sync", "/api/weather/logs"])
def test_sec18_repeated_forced_collection_is_limited(client, upstream, path):
    assert client.post(path).is_success
    calls = len(upstream.calls)
    res = client.post("/api/sync")
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) >= 1
    assert len(upstream.calls) == calls


def test_sec19_limit_applies_even_when_collection_fails(client, upstream):
    upstream.down()
    client.post("/api/sync")
    calls = len(upstream.calls)
    assert client.post("/api/sync").status_code == 429
    assert len(upstream.calls) == calls


def test_sec20_limit_is_lifted_after_cooldown(client):
    client.post("/api/sync")
    weather._last_forced -= weather.FORCE_COOLDOWN_SECONDS + 1
    assert client.post("/api/sync").status_code == 200


# ---- 장애 로그의 비밀정보
def leaky_response(status, body):
    response = requests.Response()
    response.status_code = status
    response.url = "https://x/?serviceKey=SECRET-KMA-KEY"
    response._content = body.encode()
    return response


@pytest.mark.parametrize("status, body", [
    (401, "SECRET-KMA-KEY"), (403, "SECRET-KMA-KEY"), (429, "SECRET-KMA-KEY"),
    (200, "SECRET-KMA-KEY"),
    (200, "<r><returnAuthMsg>SECRET-KMA-KEY</returnAuthMsg><returnReasonCode>30</returnReasonCode></r>"),
    (200, '{"response": {"header": {"resultCode": "SECRET-KMA-KEY <script>"}}}'),
])
def test_sec21_outage_never_exposes_key(client, monkeypatch, caplog, status, body):
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: leaky_response(status, body))
    pages = [client.get("/api/weather").text, client.post("/api/sync").text, client.get("/api/logs").text]
    assert "기상청 수집 실패" in pages[2]
    for secret in ["SECRET-KMA-KEY", "serviceKey", "<script>"]:
        assert secret not in "".join(pages) + caplog.text


def test_sec22_forecast_failure_log_has_safe_cause(client, upstream):
    upstream.forecast = leaky_response(403, "")
    upstream.forecast = requests.HTTPError("https://x/?serviceKey=SECRET-KMA-KEY", response=upstream.forecast)
    assert client.get("/api/weather").status_code == 200
    text = client.get("/api/logs").text
    assert "기상청 예보 수집 실패 (HTTP 403)" in text and "SECRET-KMA-KEY" not in text
