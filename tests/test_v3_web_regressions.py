"""SSR and proxy regression tests using only synthetic in-process telemetry."""

from datetime import datetime, timedelta, timezone
import json
import re
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from application.queries import cardio
from application.web import pages
from application.web.service import WebAppService
from core.settings import get_cities_mapping
from web import web_app
from tests.v3_ssr_fixtures import stub_v3_ssr_telemetry  # noqa: F401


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
    trailing = web_client.get("/v3/ai/consult/", params={"q": marker}, follow_redirects=False)
    assert trailing.status_code == 400
    assert marker not in trailing.text and "Location" not in trailing.headers
    assert trailing.headers["Cache-Control"] == "no-store"
    trailing_post = web_client.post("/v3/ai/consult/", json={"city_key": "moscow", "question": marker * 200}, follow_redirects=False)
    assert trailing_post.status_code == 422
    assert marker not in trailing_post.text and "Location" not in trailing_post.headers
    assert trailing_post.headers["Cache-Control"] == "no-store"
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


@pytest.mark.parametrize("hours", [24, 48])
def test_legacy_midnight_forecast_fills_requested_city_horizon_late_in_moscow_day(web_client, monkeypatch, hours):
    frozen = datetime(2026, 12, 25, 20, 30, tzinfo=timezone.utc)  # 23:30 MSK
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)
    monkeypatch.setattr(pages, "datetime", FrozenClock)
    monkeypatch.setattr(web_app.air_service, "get_current_data", AsyncMock(return_value=current_payload()))
    monkeypatch.setattr(pages, "record_city_ranking_snapshot", lambda **kwargs: None)
    midnight = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
    requested = []
    async def forecast(lat, lon, hours):
        requested.append(hours)
        return [current_payload(aqi=60, forecast=True, timestamp=midnight + timedelta(hours=i)) for i in range(hours)]
    monkeypatch.setattr(web_app.air_service, "get_forecast_data", forecast)
    response = web_client.get(f"/city/moscow?forecast_hours={hours}")
    assert response.status_code == 200
    assert requested == [hours + 23]
    points = json.loads(re.search(r"window\.FORECAST_DATA = (.*?);", response.text).group(1))
    assert len(points) == hours
    assert points[0]["timestamp"] == frozen.replace(minute=0).isoformat()
    assert points[-1]["timestamp"] == (frozen.replace(minute=0) + timedelta(hours=hours - 1)).isoformat()


def test_compare_horizon_requests_enough_then_excludes_past_and_duplicate_hours(web_client, monkeypatch):
    frozen = datetime(2026, 12, 25, 18, 30, tzinfo=timezone.utc)  # 21:30 MSK
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)
    monkeypatch.setattr(pages, "datetime", FrozenClock)
    monkeypatch.setattr(web_app.air_service, "get_current_data", AsyncMock(return_value=current_payload()))
    midnight = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
    requested = []
    async def forecast(lat, lon, hours):
        requested.append(hours)
        records = [current_payload(aqi=50, forecast=True, timestamp=midnight + timedelta(hours=i)) for i in range(hours + 2)]
        # Duplicate a valid hour and append far-future data; neither may extend the selected horizon.
        records.insert(23, records[22].copy())
        return records
    monkeypatch.setattr(web_app.air_service, "get_forecast_data", forecast)
    response = web_client.get("/compare?cities=moscow,spb")
    assert response.status_code == 200
    assert requested == [45, 45]
    payload = re.search(r'<script id="compare-forecast-data" type="application/json">\s*(.*?)\s*</script>', response.text, re.S)
    series = json.loads(payload.group(1))
    for item in series:
        assert len(item["points"]) == 24
        timestamps = [point["timestamp"] for point in item["points"]]
        assert len(set(timestamps)) == 24
        assert timestamps[0] == frozen.replace(minute=0).isoformat()
        assert timestamps[-1] == (frozen.replace(minute=0) + timedelta(hours=23)).isoformat()


def test_running_cards_render_actual_model_fields_and_zero_duration(web_client, monkeypatch):
    from domain.cardio import analyze_city_cardio
    report = analyze_city_cardio(
        city_key="moscow", city_name="Москва", region="Москва", current_aqi=180,
        pollutants={"pm2_5": 70.0, "pm10": 95.0},
        weather_data={"temperature": 10.0, "apparent_temperature": 10.0, "precipitation": 0.0,
                      "weather_code": 0, "wind_speed": 5.0, "wind_gusts": 8.0},
        hourly_forecast=[],
    )
    report.recommendations["walking"] = report.recommendations["walking"].model_copy(update={
        "max_duration_minutes": None, "breathing_tips": ["Проверочный совет дыхания"],
        "gear_tips": ["Проверочный список экипировки"],
    })
    monkeypatch.setattr(cardio, "get_city_cardio_analysis", AsyncMock(return_value=report))
    response = web_client.get("/running/moscow")
    assert response.status_code == 200
    for key, recommendation in report.recommendations.items():
        assert f'data-testid="recommendation-{key}"' in response.text
        assert recommendation.status_label in response.text
        assert recommendation.headline in response.text
        assert recommendation.description in response.text
    assert re.search(r'data-testid="duration-walking">\s*Не указан', response.text)
    assert re.search(r'data-testid="duration-tempo_run">\s*0 мин', response.text)
    assert "Проверочный совет дыхания" in response.text
    assert "Проверочный список экипировки" in response.text
    assert "Ориентир темпа:" not in response.text
    assert "лёгкие защищены" not in response.text


def test_ranking_smallest_aqi_is_not_claimed_clean_and_rejects_bad_css_color(web_client, monkeypatch):
    item = {"key": "moscow", "name": "Москва", "region": "Москва", "aqi": 160,
            "aqi_category": "Вредно", "aqi_color": "#FF0000", "nmu_level": "none"}
    malicious = {**item, "key": "spb", "name": "СПб", "aqi_color": "#FF0000;badCSS:1"}
    ranking = {"cities_count": 2, "timestamp": "2026-01-01T10:00:00Z", "summary": "Сводка", "average_aqi": 160,
               "cleanest_cities": [item, malicious], "attention_cities": [malicious]}
    monkeypatch.setattr(pages, "query_national_ranking", AsyncMock(return_value=ranking))
    response = web_client.get("/")
    assert response.status_code == 200
    assert "Города с наименьшим подтверждённым AQI" in response.text
    assert "Вредно" in response.text and "Чисто</span>" not in response.text
    assert 'style="color: #FF0000">160' in response.text
    assert 'style="color: #FFFFFF">160' in response.text
    assert "badCSS" not in response.text


@pytest.mark.parametrize("route", ["/city/moscow", "/running/novosibirsk"])
def test_ai_disclosure_identifies_configured_recipient_without_claiming_default_provider(route, stub_v3_ssr_telemetry):
    """Both UI surfaces disclose all transmitted inputs before any submit control."""
    response = TestClient(web_app.app).get(route)
    assert response.status_code == 200
    component = response.text.split('id="ai-advisor-container"', 1)[1].split('</section>', 1)[0]
    disclosure = component.index("настроенному внешнему ИИ-провайдеру")
    assert disclosure < component.index('class="ai-preset-btn')
    assert disclosure < component.index('id="ai-consult-form"')
    assert "выбранный город, данные о погоде и качестве воздуха и текст вопроса могут быть переданы" in component
    assert "локальный справочный анализ" in component
    assert "Не указывайте персональные сведения или медицинские данные" in component
    assert "Groq" not in component and "gpt-oss-120b" not in component
    assert "Результат консультации" in component
    assert "AirTrace обрабатывает запрос" in component
