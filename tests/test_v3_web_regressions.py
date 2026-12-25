"""SSR and proxy regression tests using only synthetic in-process telemetry."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from application.queries import cardio
from application.web.service import WebAppService
from core.settings import get_cities_mapping
from web import web_app


def current_payload(*, aqi=80, stale=False, forecast=False, timestamp=None):
    now = datetime.now(timezone.utc)
    return {
        "aqi": {"value": aqi, "category": "Умеренное", "color": "#FFAA00"},
        "pollutants": {"pm2_5": 22.0, "pm10": 35.0},
        "timestamp": (timestamp or now).isoformat(),
        "metadata": {
            "data_source": "forecast" if forecast else "live",
            "freshness": "stale" if stale else "fresh",
            "confidence": 0.9,
            "fallback_used": False,
        },
    }


@pytest.fixture
def web_client(monkeypatch):
    service = web_app.air_service
    monkeypatch.setattr(service, "get_forecast_data", AsyncMock(return_value=[]))
    monkeypatch.setattr(service, "get_history_data", AsyncMock(return_value={"items": []}))
    monkeypatch.setattr(service, "get_trends_data", AsyncMock(return_value={"summary": "", "points": []}))
    monkeypatch.setattr(service, "check_health", AsyncMock(return_value={"status": "healthy", "reachable": True}))
    monkeypatch.setattr(cardio, "get_city_cardio_analysis", AsyncMock(side_effect=RuntimeError("synthetic outage")))
    return TestClient(web_app.app)


def test_running_outage_does_not_render_fake_score_or_ai(web_client):
    response = web_client.get("/running/moscow")
    assert response.status_code == 200
    assert 'data-testid="cardio-unavailable"' in response.text
    assert "Данные для RunScore недоступны" in response.text
    assert 'id="ai-consult-form"' not in response.text
    assert "Общий индекс пробежки" not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert web_client.get("/running/nonexistent_xyz").status_code == 404


def test_custom_coordinates_do_not_offer_wrong_city_ai(web_client, monkeypatch):
    monkeypatch.setattr(web_app.air_service, "get_current_data", AsyncMock(return_value=current_payload()))
    response = web_client.get("/custom?lat=56&lon=40&city_name=MyPoint")
    assert response.status_code == 200
    assert "MyPoint" in response.text
    assert 'id="ai-consult-form"' not in response.text


def test_stale_current_is_not_ranked_shared_or_presented_as_live(web_client, monkeypatch):
    monkeypatch.setattr(web_app.air_service, "get_current_data", AsyncMock(return_value=current_payload(stale=True, aqi=1)))
    response = web_client.get("/city/moscow")
    assert response.status_code == 200
    assert 'data-testid="current-aqi-unavailable"' in response.text
    assert 'id="city-meta"' not in response.text
    assert 'id="city-share-btn"' not in response.text
    assert 'id="ai-consult-form"' not in response.text


def test_compare_excludes_invalid_cities_and_refuses_single_measurement(web_client, monkeypatch):
    moscow = get_cities_mapping()["moscow"]

    async def current(lat, lon):
        if lat == moscow["lat"] and lon == moscow["lon"]:
            return current_payload(aqi=165)
        return current_payload(aqi=1, stale=True)

    monkeypatch.setattr(web_app.air_service, "get_current_data", current)
    response = web_client.get("/compare?cities=moscow,moscow,spb")
    assert response.status_code == 200
    assert response.text.count("AQI сейчас") == 2
    assert "Недостаточно проверенных данных для сравнительного вердикта" in response.text
    assert "Лидер чистоты:" not in response.text
    assert response.text.count('data-testid="compare-aqi-unavailable"') == 1
    assert "Проверенные данные доступны для 1 из 2 городов" in response.text


def test_compare_verdict_uses_only_two_verified_cities(web_client, monkeypatch):
    cities = get_cities_mapping()
    lat_aqi = {cities["moscow"]["lat"]: 165, cities["spb"]["lat"]: 140}

    async def current(lat, lon):
        return current_payload(aqi=lat_aqi.get(lat, 1), stale=lat not in lat_aqi)

    monkeypatch.setattr(web_app.air_service, "get_current_data", current)
    response = web_client.get("/compare?cities=moscow,spb,kazan")
    assert response.status_code == 200
    assert "Проверенные данные доступны для 2 из 3 городов" in response.text
    assert "Самый низкий подтверждённый AQI — в г. Санкт-Петербург (140)." in response.text
    assert "Разница индексов: 25 пунктов." in response.text
    assert response.text.count('data-testid="compare-aqi-unavailable"') == 1


def test_city_forecast_one_valid_point_serializes_and_excludes_invalid(web_client, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(web_app.air_service, "get_current_data", AsyncMock(return_value=current_payload()))
    monkeypatch.setattr(web_app.air_service, "get_forecast_data", AsyncMock(return_value=[
        current_payload(aqi=100, forecast=True, timestamp=now + timedelta(hours=1)),
        current_payload(aqi=0, forecast=True, stale=True, timestamp=now + timedelta(hours=2)),
    ]))
    response = web_client.get("/city/moscow")
    assert response.status_code == 200
    assert "Прогноз не подтверждён" in response.text
    assert '"aqi": 100' in response.text
    assert '"aqi": 0' not in response.text


def test_proxy_validates_body_and_never_echoes_question(web_client, monkeypatch):
    marker = "PRIVATE_SYNTHETIC_QUESTION"
    call = AsyncMock(return_value={
        "city_key": "moscow", "city_name": "Москва", "verdict": "Mock answer", "model": "mock",
        "cached": False, "remaining_daily": 3, "generated_at": "2026-01-01",
    })
    monkeypatch.setattr(web_app.air_service, "get_ai_consultation", call)
    valid = web_client.post("/v3/ai/consult", json={"city_key": "moscow", "question": marker})
    assert valid.status_code == 200
    assert valid.json()["verdict"] == "Mock answer"
    assert valid.headers["Cache-Control"] == "no-store"
    call.assert_awaited_once_with(payload={"city_key": "moscow", "question": marker, "force_refresh": False})
    invalid = web_client.post("/v3/ai/consult", json={"city_key": "moscow", "question": marker * 200})
    assert invalid.status_code == 422
    assert marker not in invalid.text
    assert invalid.headers["Cache-Control"] == "no-store"
    bad_get = web_client.get("/v3/ai/consult", params={"q": marker})
    assert bad_get.status_code == 400
    assert marker not in bad_get.text
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_ai_proxy_calls_only_configured_backend_and_redacts_backend_failure():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.headers)))
        return httpx.Response(422, json={"detail": "PRIVATE_INPUT_FROM_BACKEND"})

    service = WebAppService(alerts_api_base_url="http://api.test", alerts_transport=httpx.MockTransport(handler))
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        await service.get_ai_consultation(payload={"city_key": "moscow", "question": "make no provider call"})
    assert exc.value.status_code == 422
    assert "PRIVATE_INPUT" not in exc.value.detail
    assert len(seen) == 1
    assert seen[0][:2] == ("POST", "/v3/ai/consult")
    assert "x-api-key" not in seen[0][2]
