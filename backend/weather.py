"""날씨 수집 (기상청 초단기실황·초단기예보)과 캐시

환경 변수 (프로젝트 루트의 .env에서 자동으로 읽음):
  KMA_SERVICE_KEY   필수. 공공데이터포털 기상청 단기예보 API의 일반 인증키(Decoding)
  KMA_END_POINT     기상청 단기예보 API 주소
  SKY_LOCATION      지역명 (기본: 서울)
  SKY_NX, SKY_NY    기상청 격자 좌표 (기본: 55, 127)
"""

import math
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv
from fastapi import HTTPException
from pydantic import ValidationError

from backend import database
from backend.agent_log import add_log, now_kst
from backend.models import Weather

load_dotenv(Path(__file__).resolve().parent.parent / ".env")  # 프로젝트 루트의 .env

LOCATION = os.getenv("SKY_LOCATION", "서울")
NX = int(os.getenv("SKY_NX", "55"))
NY = int(os.getenv("SKY_NY", "127"))
KMA_SERVICE_KEY = os.getenv("KMA_SERVICE_KEY", "").strip()


def kma_url(endpoint: str, operation: str) -> str:
    """KMA_END_POINT 표기 차이를 정리한다. 인증키 보호를 위해 항상 HTTPS를 쓴다."""
    base = endpoint.strip().rstrip("/").removesuffix("/getUltraSrtNcst").removesuffix("/getUltraSrtFcst")
    if base.startswith("http://"):
        base = "https://" + base.removeprefix("http://")
    return f"{base}/{operation}"


KMA_END_POINT = os.getenv("KMA_END_POINT") or "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
KMA_URL = kma_url(KMA_END_POINT, "getUltraSrtNcst")  # 초단기실황
KMA_FORECAST_URL = kma_url(KMA_END_POINT, "getUltraSrtFcst")  # 초단기예보
KMA_SOURCE = "Korea Meteorological Administration (KMA)"
HISTORY_HOURS = 6  # 온도 트렌드에 표시할 지난 시간
CACHE_SECONDS = 300
FORCE_COOLDOWN_SECONDS = 10  # 강제 수집 최소 간격 (기상청 일일 호출 한도 보호)
TIMEOUT = 8

# 기상청 강수형태(PTY) 코드
KMA_PTY = {"1": "비", "2": "비/눈", "3": "눈", "5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림"}
# 기상청 하늘상태(SKY) 코드
KMA_SKY = {"1": "맑음", "3": "구름 많음", "4": "흐림"}


class WeatherUnavailable(Exception):
    pass


class KmaNoData(ValueError):
    """요청한 시각의 자료가 아직 없음"""


def kma_number(value: str | None) -> float | None:
    """기상청 값을 숫자로 바꾼다. 빈 값, 문자, 결측값(±900 이상)은 None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if abs(number) < 900 else None


def request_kma(url: str, base: datetime, base_time: str) -> list[dict]:
    res = requests.get(
        url,
        params={
            "serviceKey": KMA_SERVICE_KEY, "pageNo": 1, "numOfRows": 100, "dataType": "JSON",
            "base_date": base.strftime("%Y%m%d"), "base_time": base_time, "nx": NX, "ny": NY,
        },
        timeout=TIMEOUT,
    )
    res.raise_for_status()
    body = res.json()["response"]
    code = body["header"]["resultCode"]
    if code == "03":
        raise KmaNoData
    if code != "00":
        raise ValueError(f"기상청 오류 코드 {code}")
    return body["body"]["items"]["item"]


def parse_temperature(items: list[dict]) -> float:
    """실황 응답에서 기온을 꺼낸다."""
    values = {i["category"]: i["obsrValue"] for i in items}
    temperature = kma_number(values.get("T1H"))
    if temperature is None:
        raise ValueError("기상청 기온 결측")
    return temperature


def fetch_observation(base: datetime) -> list[dict]:
    return request_kma(KMA_URL, base, base.strftime("%H00"))


def fetch_forecast() -> tuple[str | None, dict[str, float]]:
    """초단기예보에서 (현재와 가장 가까운 하늘 상태, 시각별 예상 기온)을 가져온다."""
    now = now_kst()
    base = now - timedelta(minutes=45)  # 매시 30분 자료가 약 45분에 제공된다
    this_hour = now.strftime("%Y-%m-%dT%H:00")
    sky, temperatures = {}, {}
    try:
        for item in request_kma(KMA_FORECAST_URL, base, base.strftime("%H30")):
            at = datetime.strptime(item["fcstDate"] + item["fcstTime"], "%Y%m%d%H%M").strftime("%Y-%m-%dT%H:%M")
            if item["category"] == "SKY" and at >= this_hour:  # 지난 시각의 예보는 제외
                sky[at] = item["fcstValue"]
            elif item["category"] == "T1H" and (value := kma_number(item["fcstValue"])) is not None:
                temperatures[at] = value
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"기상청 예보 수집 실패 ({type(exc).__name__})")
        return None, {}
    return KMA_SKY.get(sky[min(sky)]) if sky else None, temperatures


_history: dict[str, float] = {}  # 지난 실황 기온. 바뀌지 않는 값이라 시각마다 한 번만 조회한다


def fetch_past_temperature(base: datetime) -> float | None:
    try:
        return parse_temperature(fetch_observation(base))
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None  # 빠진 시각은 트렌드에서 생략


def feels_like(temperature: float, humidity: float | None, wind: float | None, month: int) -> float | None:
    """기상청 체감온도 공식. 5~9월은 습도, 나머지는 바람(m/s)을 반영한다."""
    if 5 <= month <= 9:
        if humidity is None:
            return None
        ta, rh = temperature, humidity
        tw = (ta * math.atan(0.151977 * math.sqrt(rh + 8.313659)) + math.atan(ta + rh)
              - math.atan(rh - 1.67633) + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)
        return round(-0.2442 + 0.55399 * tw + 0.45535 * ta - 0.0022 * tw ** 2 + 0.00278 * tw * ta + 3.0, 1)
    if wind is None:
        return None
    if temperature > 10 or wind < 1.3:
        return temperature
    v = (wind * 3.6) ** 0.16
    return round(13.12 + 0.6215 * temperature - 11.37 * v + 0.3965 * v * temperature, 1)


def fetch_kma() -> dict:
    """기상청 초단기실황(getUltraSrtNcst)의 현재 날씨에 전후 6시간 기온을 더한다."""
    # 매시 정각 자료는 약 10분 뒤 제공되므로 15분 여유를 둔다.
    base = now_kst() - timedelta(minutes=15)
    try:
        items = fetch_observation(base)
    except KmaNoData:  # 발표가 늦어지면 한 시간 전 자료를 쓴다
        base -= timedelta(hours=1)
        items = fetch_observation(base)
    temperature = parse_temperature(items)
    values = {i["category"]: i["obsrValue"] for i in items}
    humidity, wind = kma_number(values.get("REH")), kma_number(values.get("WSD"))

    def key(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%dT%H:00")

    observed_at = key(base)
    hours = [base - timedelta(hours=h) for h in range(HISTORY_HOURS, 0, -1)]
    missing = [h for h in hours if key(h) not in _history]
    with ThreadPoolExecutor(HISTORY_HOURS + 1) as pool:
        forecast = pool.submit(fetch_forecast)
        for hour, past in zip(missing, pool.map(fetch_past_temperature, missing)):
            if past is not None:
                _history[key(hour)] = past
        sky, predicted = forecast.result()
    _history[observed_at] = temperature
    wanted = [key(h) for h in hours] + [observed_at]
    for old in set(_history) - set(wanted):
        del _history[old]

    trend = [{"time": t, "temperature": _history[t], "forecast": False} for t in wanted if t in _history]
    trend += [{"time": t, "temperature": v, "forecast": True} for t, v in sorted(predicted.items()) if t > observed_at]
    return {
        "source": KMA_SOURCE,
        # 비나 눈이 오면 강수형태, 아니면 하늘 상태
        "condition": KMA_PTY.get(str(values.get("PTY"))) or sky or "강수 없음",
        "temperature": temperature,
        "feels_like": feels_like(temperature, humidity, wind, base.month),
        "humidity": humidity,
        "wind_speed": wind,
        "precipitation": kma_number(values.get("RN1")),
        "observed_at": observed_at,
        "trend": trend,
    }


def collect_weather() -> Weather:
    try:
        return Weather(location=LOCATION, fetched_at=now_kst().isoformat(timespec="seconds"), **fetch_kma())
    except ValidationError:
        add_log("ERROR", "WeatherAgent", "비정상 기상 데이터를 폐기했습니다")
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # 예외 메시지에는 인증키가 든 URL이 포함될 수 있어 종류만 기록한다.
        add_log("ERROR", "WeatherAgent", f"기상청 수집 실패 ({type(exc).__name__})")
    raise WeatherUnavailable


def save_log(weather: Weather) -> int | None:
    """DB에 적재한다. 실패해도 날씨 응답은 계속 제공한다."""
    try:
        return database.save(weather.temperature, weather.condition, weather.fetched_at)
    except sqlite3.Error as exc:
        add_log("ERROR", "Database", f"적재 실패 ({type(exc).__name__})")
        return None


_lock = threading.Lock()
_cached: Weather | None = None
_cached_at = 0.0
_last_forced: float | None = None


def get_weather(force: bool = False) -> Weather:
    global _cached, _cached_at, _last_forced
    if not KMA_SERVICE_KEY:
        raise HTTPException(503, "기상청 인증키가 없습니다. .env에 KMA_SERVICE_KEY를 설정하세요.")
    with _lock:
        if force:
            now = time.monotonic()
            if _last_forced is not None and now - _last_forced < FORCE_COOLDOWN_SECONDS:
                raise HTTPException(
                    429, f"동기화는 {FORCE_COOLDOWN_SECONDS}초에 한 번만 할 수 있습니다.",
                    headers={"Retry-After": str(FORCE_COOLDOWN_SECONDS)},
                )
            _last_forced = now
        if _cached and not force and time.monotonic() - _cached_at < CACHE_SECONDS:
            return _cached
        try:
            weather = collect_weather()
        except WeatherUnavailable:
            if _cached is None:
                raise HTTPException(503, "기상청 날씨 데이터를 가져올 수 없습니다. 네트워크 연결과 인증키를 확인하세요.")
            add_log("WARN", "WeatherAgent", "갱신 실패, 이전 데이터를 유지합니다")
            return _cached.model_copy(update={"stale": True})
        weather.log_id = save_log(weather)
        _cached, _cached_at = weather, time.monotonic()
        add_log("INFO", "WeatherAgent",
                f"{weather.location} {weather.temperature}°C, {weather.condition} 수집 · 출처: {weather.source}")
        if weather.log_id is not None:
            add_log("INFO", "Database", f"weather_logs #{weather.log_id} 적재 완료")
        return weather
