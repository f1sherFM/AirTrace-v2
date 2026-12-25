"""Offline regressions for v3 API data provenance, timing, and middleware."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api.v3 import routes
from application.queries import cardio, ranking
from application.queries.data_quality import is_verified_air_quality
from application.queries.readonly import _degraded_air_quality
from config import config
from core.app_factory import create_api_app
from infrastructure.integrations.open_meteo_weather import OpenMeteoWeatherService
from infrastructure.rate_limiting.rate_limit_middleware import RateLimitMiddleware
from schemas import AQIInfo, AirQualityData, LocationInfo, PollutantData, ResponseMetadata
from utils import MOSCOW_TZ


def air(*, at=None, source="live", score=40, fallback=False, freshness="fresh", pollutants=True):
    return AirQualityData(
        timestamp=at or datetime.now(timezone.utc),
        location=LocationInfo(latitude=55.75, longitude=37.61),
        aqi=AQIInfo(value=score, category="Хорошо", color="#00E400", description="test"),
        pollutants=PollutantData(pm2_5=10 if pollutants else None, pm10=15 if pollutants else None),
        recommendations="test", nmu_risk="low",
        metadata=ResponseMetadata(data_source=source, freshness=freshness, fallback_used=fallback, confidence=0.9),
    )


def current_weather(*, now=None):
    return {"timestamp": (now or datetime.now(timezone.utc)).isoformat(), "temperature": 10.0,
            "apparent_temperature": 10.0, "precipitation": 0.0, "weather_code": 0,
            "wind_speed": 5.0, "wind_gusts": 8.0}


@pytest.mark.parametrize("data", [air(source="fallback"), air(fallback=True), air(freshness="stale"), air(pollutants=False)])
def test_advisories_do_not_recommend_using_untrusted_input(monkeypatch, data):
    monkeypatch.setattr(routes, "query_current_air_quality", AsyncMock(return_value=data))
    client = TestClient(create_api_app())
    for path in ("/v3/current?city=moscow", "/v3/activities/advice?city=moscow"):
        response = client.get(path)
        assert response.status_code == 200
        payload = response.json().get("advisory", response.json())
        assert payload["data_available"] is False
        assert all(item["status"] == "unavailable" for item in payload["activities"])


def test_incomplete_particulate_data_is_not_verified():
    partial = air().model_copy(update={"pollutants": PollutantData(pm2_5=10)})
    assert not is_verified_air_quality(partial)


def test_degraded_payload_does_not_claim_fresh_live():
    fallback = _degraded_air_quality(air().model_dump())
    assert fallback.metadata.fallback_used
    assert fallback.metadata.freshness == "stale"
    assert fallback.data_source == "fallback"
    assert not is_verified_air_quality(fallback)


@pytest.mark.asyncio
async def test_expired_ranking_entries_refresh(monkeypatch):
    snapshots = {}
    monkeypatch.setattr(ranking, "_CITY_SNAPSHOTS_CACHE", snapshots)
    for key in ("moscow", "spb", "kazan", "ekaterinburg", "chelyabinsk", "sochi"):
        ranking.record_city_ranking_snapshot(key, key, 55.0, 37.0, 40, "Хорошо", "#00E400")
        ts, record = snapshots[key]
        snapshots[key] = (ts - ranking.SNAPSHOT_CACHE_TTL_SECONDS - 1, record)
    fetch = AsyncMock(return_value=air())
    monkeypatch.setattr(ranking, "query_current_air_quality", fetch)
    result = await ranking.query_national_ranking()
    assert fetch.await_count == 6
    assert result.cities_count == 6



def test_ranking_snapshot_ttl_uses_observation_not_visit_time(monkeypatch):
    snapshots = {}
    monkeypatch.setattr(ranking, "_CITY_SNAPSHOTS_CACHE", snapshots)
    observed = datetime.now(timezone.utc) - timedelta(minutes=25)
    for _ in range(2):
        ranking.record_city_ranking_snapshot("moscow", "Москва", 55.0, 37.0, 40,
                                            "Хорошо", "#00E400", observed_at=observed)
    assert snapshots["moscow"][0] == observed.timestamp()
    ranking.record_city_ranking_snapshot("spb", "Санкт-Петербург", 59.0, 30.0, 40,
                                        "Хорошо", "#00E400", observed_at=observed - timedelta(minutes=10))
    assert "spb" not in snapshots


@pytest.mark.asyncio
async def test_simultaneous_ranking_requests_share_warmup(monkeypatch):
    monkeypatch.setattr(ranking, "_CITY_SNAPSHOTS_CACHE", {})
    gate = asyncio.Event()
    async def delayed_fetch(**kwargs):
        await gate.wait()
        return air()
    fetch = AsyncMock(side_effect=delayed_fetch)
    monkeypatch.setattr(ranking, "query_current_air_quality", fetch)
    callers = [asyncio.create_task(ranking.query_national_ranking()) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*callers)
    assert fetch.await_count == 6
    assert all(result.cities_count == 6 for result in results)


@pytest.mark.asyncio
async def test_ranking_skips_fabricated_data(monkeypatch):
    monkeypatch.setattr(ranking, "_CITY_SNAPSHOTS_CACHE", {})
    monkeypatch.setattr(ranking, "query_current_air_quality", AsyncMock(return_value=air(fallback=True)))
    result = await ranking.query_national_ranking()
    assert result.cities_count == 0
    assert result.average_aqi is None
    assert result.all_rankings == []


@pytest.mark.parametrize("air_unavailable,weather_unavailable", [(True, False), (False, True)])
def test_cardio_upstream_outage_fails_closed(monkeypatch, air_unavailable, weather_unavailable):
    monkeypatch.setattr(cardio, "query_current_air_quality", AsyncMock(return_value=air(fallback=air_unavailable)))
    monkeypatch.setattr(cardio, "query_forecast_air_quality", AsyncMock(return_value=[]))
    weather = {"current": current_weather(), "hourly": []} if not weather_unavailable else {"current": {"temperature": None}}
    monkeypatch.setattr(cardio.open_meteo_weather_service, "get_weather", AsyncMock(return_value=weather))
    response = TestClient(create_api_app()).get("/v3/cardio/moscow")
    assert response.status_code == 503
    assert response.headers["X-AirTrace-API-Version"] == "3"
    assert "overall_score" not in response.json()


def test_cardio_forecasts_join_real_time_not_list_index(monkeypatch):
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    first = hour + timedelta(hours=1)
    second = hour + timedelta(hours=2)
    def in_moscow(instant):
        return instant.astimezone(MOSCOW_TZ).replace(tzinfo=None)
    forecast = [air(at=in_moscow(first), source="forecast", score=31),
                air(at=in_moscow(second), source="forecast", score=170)]
    monkeypatch.setattr(cardio, "query_current_air_quality", AsyncMock(return_value=air()))
    monkeypatch.setattr(cardio, "query_forecast_air_quality", AsyncMock(return_value=forecast))
    weather = {"current": current_weather(now=now), "hourly": [current_weather(now=second)]}
    monkeypatch.setattr(cardio.open_meteo_weather_service, "get_weather", AsyncMock(return_value=weather))
    response = TestClient(create_api_app()).get("/v3/cardio/moscow")
    assert response.status_code == 200
    timeline = response.json()["hourly_timeline"]
    assert len(timeline) == 1
    assert timeline[0]["aqi"] == 170
    assert datetime.fromisoformat(timeline[0]["timestamp"]) == second


def test_weather_parser_ignores_past_hours_and_null_forecast_data():
    service = OpenMeteoWeatherService()
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    def upstream_time(value):
        return value.replace(tzinfo=None).isoformat(timespec="minutes")
    fields = {"temperature_2m": 10, "apparent_temperature": 10, "precipitation": 0,
              "weather_code": 0, "wind_speed_10m": 5, "wind_gusts_10m": 8}
    raw = {"current": {**fields, "time": upstream_time(now)},
           "hourly": {**{k: [v, v, v] for k, v in fields.items()},
                      "temperature_2m": [8, None, 10],
                      "time": [upstream_time(hour - timedelta(hours=1)), upstream_time(hour),
                               upstream_time(hour + timedelta(hours=1))]}}
    parsed = service._process_weather_payload(raw)
    assert len(parsed["hourly"]) == 1
    assert datetime.fromisoformat(parsed["hourly"][0]["timestamp"]) == hour + timedelta(hours=1)
    raw["current"]["temperature_2m"] = None
    with pytest.raises(ValueError):
        service._process_weather_payload(raw)


def test_v3_forecast_unsafe_windows_not_described_as_safe(monkeypatch):
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    items = [air(at=hour - timedelta(hours=1), source="forecast", score=1), air(at=hour, source="forecast", score=200)]
    monkeypatch.setattr(routes, "query_forecast_air_quality", AsyncMock(return_value=items))
    response = TestClient(create_api_app()).get("/v3/forecast?city=moscow&hours=24")
    assert response.status_code == 200
    assert response.json()["summary"]["hours"] == 1
    assert response.json()["summary"]["requested_hours"] == 24
    assert response.json()["summary"]["complete"] is False
    assert response.json()["summary"]["safest_hour"] is None


def test_ai_question_rejected_in_get_and_validation_does_not_echo(monkeypatch):
    hook = AsyncMock()
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", hook)
    client = TestClient(create_api_app())
    secret = "SYNTHETIC_QUESTION_SENTINEL"
    for response in (client.get("/v3/ai/consult", params={"q": secret}),
                     client.post("/v3/ai/consult", json={"city_key": "moscow", "question": secret * 100})):
        assert response.status_code in (400, 422)
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-AirTrace-API-Version"] == "3"
        assert secret not in response.text
    assert hook.await_count == 0


def test_rate_limit_enabled_app_factory_and_trusted_proxy_chain(monkeypatch):
    monkeypatch.setattr(config.performance, "rate_limiting_enabled", True)
    monkeypatch.setattr(config.performance, "rate_limit_trust_forwarded_headers", True)
    monkeypatch.setattr(config.performance, "rate_limit_trusted_proxy_ips", ["10.0.0.0/8"])
    app = create_api_app()
    assert app.build_middleware_stack() is not None
    middleware = RateLimitMiddleware(app=FastAPI(), trust_forwarded_headers=True, trusted_proxy_ips=["10.0.0.0/8"])
    req = SimpleNamespace(client=SimpleNamespace(host="10.0.0.2"),
                          headers={"X-Forwarded-For": "203.0.113.1, 198.51.100.5, 10.0.0.1"})
    assert middleware._extract_client_ip(req) == "198.51.100.5"
    req.headers["X-Forwarded-For"] = "evil"
    assert middleware._extract_client_ip(req) == "10.0.0.2"


@pytest.mark.asyncio
async def test_rate_limiter_does_not_retry_downstream_request():
    middleware = RateLimitMiddleware(app=FastAPI(), ip_rate_limit_enabled=False)
    middleware.rate_limiter.check_rate_limit = AsyncMock(return_value=SimpleNamespace(allowed=True, current_usage=1, limit=10))
    request = Request({"type": "http", "method": "POST", "path": "/v3/ai/consult", "headers": [], "client": ("127.0.0.1", 123)})
    endpoint = AsyncMock(side_effect=RuntimeError("endpoint fault"))
    with pytest.raises(RuntimeError):
        await middleware.dispatch(request, endpoint)
    assert endpoint.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("age,freshness", [(5, "fresh"), (120, "stale"), (-60, "unknown"), (None, "unknown")])
async def test_real_provider_observation_timestamp_controls_freshness(monkeypatch, age, freshness):
    from services import AirQualityService

    service = AirQualityService()
    monkeypatch.setattr(service, "_get_weather_data", AsyncMock(return_value=None))
    observation = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=age or 0)
    payload = {"latitude": 55.75, "longitude": 37.61, "current": {"pm2_5": 8.0, "pm10": 15.0}}
    if age is not None:
        payload["current"]["time"] = observation.astimezone(MOSCOW_TZ).replace(tzinfo=None).isoformat(timespec="minutes")
    result = await service._process_current_data(payload, 55.75, 37.61)
    assert result.metadata.freshness == freshness
    assert is_verified_air_quality(result) == (freshness == "fresh")
    assert result.pollutants.pm2_5 == 8.0
    if age is not None:
        assert result.timestamp == observation
    if freshness != "fresh":
        assert result.metadata.confidence < 0.5


@pytest.mark.asyncio
async def test_provider_forecast_preserves_hours_with_missing_optional_arrays(monkeypatch):
    from services import AirQualityService

    service = AirQualityService()
    monkeypatch.setattr(service, "_get_weather_data", AsyncMock(return_value=None))
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    times = [(hour + timedelta(hours=i)).astimezone(MOSCOW_TZ).replace(tzinfo=None).isoformat(timespec="minutes") for i in range(3)]
    raw = {"latitude": 55.75, "longitude": 37.61,
           "hourly": {"time": times, "pm2_5": [8.0, 9.0, 10.0], "pm10": [15.0],
                      "sulphur_dioxide": [None, "broken", 1.0]}}
    items = await service._process_forecast_data(raw, 55.75, 37.61)
    assert [item.timestamp for item in items] == [hour + timedelta(hours=i) for i in range(3)]
    assert items[1].pollutants.pm10 is None
    assert items[1].pollutants.so2 is None
    assert items[2].pollutants.so2 == 1.0
    assert is_verified_air_quality(items[0], forecast=True)
    assert not is_verified_air_quality(items[1], forecast=True)


def test_ai_consult_trailing_slash_never_redirects_or_logs_question(monkeypatch, capsys):
    hook = AsyncMock()
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", hook)
    client = TestClient(create_api_app(), follow_redirects=False)
    sentinel = "PRIVATE_SYNTHETIC_QUESTION_SENTINEL"
    response = client.get("/v3/ai/consult/", params={"q": sentinel})
    assert response.status_code == 400
    assert response.headers["Cache-Control"] == "no-store"
    assert "location" not in response.headers
    assert sentinel not in response.text
    too_long = client.post("/v3/ai/consult/", json={"city_key": "moscow", "question": sentinel * 100})
    assert too_long.status_code == 422
    assert too_long.headers["Cache-Control"] == "no-store"
    assert sentinel not in too_long.text
    assert sentinel not in capsys.readouterr().err
    assert hook.await_count == 0


def test_city_search_does_not_match_all_for_empty_transliteration_and_total_before_limit():
    from application.queries.cities import search_cities
    from core.settings import load_cities_config

    results = search_cities(query="ь")
    assert len(results.cities) < len(load_cities_config().cities)
    assert all("ь" in item.name.lower() or "ь" in (item.region or "").lower() for item in results.cities)
    full = search_cities(query="а", limit=100)
    limited = search_cities(query="а", limit=1)
    assert limited.total == full.total > len(limited.cities) == 1


@pytest.mark.asyncio
async def test_ranking_dominant_pollutant_uses_normalized_index(monkeypatch):
    from core.settings import load_cities_config
    monkeypatch.setattr(ranking, "_CITY_SNAPSHOTS_CACHE", {})
    data = air().model_copy(update={"pollutants": PollutantData(pm2_5=10, pm10=15, no2=150)})
    monkeypatch.setattr(ranking, "query_current_air_quality", AsyncMock(return_value=data))
    item = await ranking._fetch_city_ranking_item("moscow", load_cities_config().cities["moscow"])
    assert item.dominant_pollutant == "NO2"


def test_legacy_trusted_proxy_config_opt_in_and_explicit_disable(monkeypatch):
    from config import PerformanceConfig
    monkeypatch.setenv("RATE_LIMIT_TRUSTED_PROXIES", "198.51.100.0/24")
    monkeypatch.delenv("PERFORMANCE_RATE_LIMIT_TRUST_FORWARDED_HEADERS", raising=False)
    monkeypatch.delenv("PERFORMANCE_RATE_LIMIT_TRUSTED_PROXY_IPS", raising=False)
    request = SimpleNamespace(client=SimpleNamespace(host="198.51.100.2"), headers={"X-Forwarded-For": "203.0.113.1"})
    cfg = PerformanceConfig()
    def source(performance):
        middleware = RateLimitMiddleware(app=FastAPI(), trust_forwarded_headers=performance.rate_limit_trust_forwarded_headers,
                                         trusted_proxy_ips=performance.rate_limit_trusted_proxy_ips)
        return middleware._extract_client_ip(request)
    assert source(cfg) == "203.0.113.1"
    monkeypatch.setenv("PERFORMANCE_RATE_LIMIT_TRUST_FORWARDED_HEADERS", "false")
    assert source(PerformanceConfig()) == "198.51.100.2"
    monkeypatch.setenv("PERFORMANCE_RATE_LIMIT_TRUST_FORWARDED_HEADERS", "true")
    monkeypatch.setenv("PERFORMANCE_RATE_LIMIT_TRUSTED_PROXY_IPS", "10.0.0.0/8")
    assert source(PerformanceConfig()) == "198.51.100.2"


def test_public_ai_ip_rate_limit_never_consumes_private_alert_budget():
    from infrastructure.rate_limiting.rate_limiter import RateLimiter
    limiter = RateLimiter()
    limiter._redis_enabled = False
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, rate_limiter=limiter, max_requests_per_ip_per_minute=2)
    @app.post("/v3/ai/consult")
    @app.post("/v3/ai/consult/")
    async def consult():
        return {"ok": True}
    @app.post("/v2/alerts")
    async def alert():
        return {"ok": True}
    client = TestClient(app)
    assert client.post("/v3/ai/consult").headers["X-RateLimit-Policy"] == "ai-consult"
    assert client.post("/v3/ai/consult/").status_code == 200
    blocked = client.post("/v3/ai/consult")
    assert blocked.status_code == 429
    assert blocked.headers["Cache-Control"] == "no-store"
    alert_response = client.post("/v2/alerts")
    assert alert_response.status_code == 200
    assert alert_response.headers["X-RateLimit-Policy"] == "alerts-write"


def test_weather_cache_keeps_full_next_24h_across_hour_boundary(monkeypatch):
    from infrastructure.integrations import open_meteo_weather as weather_module
    class FrozenDateTime(datetime):
        instant = datetime(2026, 12, 24, 23, 59, tzinfo=timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)
    monkeypatch.setattr(weather_module, "datetime", FrozenDateTime)
    service = OpenMeteoWeatherService()
    start = FrozenDateTime.instant.replace(minute=0)
    fields = {"temperature_2m": 10, "apparent_temperature": 10, "precipitation": 0,
              "weather_code": 0, "wind_speed_10m": 5, "wind_gusts_10m": 8}
    raw = {"current": {**fields, "time": FrozenDateTime.instant.isoformat()},
           "hourly": {**{k: [v] * 25 for k, v in fields.items()},
                      "time": [(start + timedelta(hours=i)).isoformat() for i in range(25)]}}
    cached = service._process_weather_payload(raw)
    assert len(cached["hourly"]) == 25
    assert len(service._select_hourly_window(cached)["hourly"]) == 24
    FrozenDateTime.instant += timedelta(minutes=2)
    shifted = service._select_hourly_window(cached)["hourly"]
    assert len(shifted) == 24
    assert datetime.fromisoformat(shifted[-1]["timestamp"]) == start + timedelta(hours=24)
    raw["current"]["weather_code"] = 98  # unsupported provider code
    with pytest.raises(ValueError):
        service._process_weather_payload(raw)
