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
