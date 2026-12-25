"""Deterministic telemetry for SSR presentation tests, with no provider calls."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from application.web.service import WebAppService
from core.settings import get_cities_mapping
from domain.cardio import analyze_city_cardio


POLLUTANTS = {"pm2_5": 8.0, "pm10": 15.0, "no2": 10.0, "so2": 3.0, "o3": 20.0}
WEATHER = {
    "temperature": 10.0,
    "apparent_temperature": 10.0,
    "precipitation": 0.0,
    "weather_code": 0,
    "wind_speed": 5.0,
    "wind_gusts": 8.0,
}


def _payload(lat: float, lon: float, timestamp: datetime, *, forecast=False):
    # Distinct AQIs let the comparison test exercise an actual comparative verdict.
    value = 20 + int(abs(lon)) % 25
    return {
        "timestamp": timestamp.isoformat(),
        "location": {"latitude": lat, "longitude": lon},
        "aqi": {"value": value, "category": "Хорошее", "color": "#00E400"},
        "nmu_risk": "low",
        "pollutants": dict(POLLUTANTS),
        "metadata": {
            "data_source": "forecast" if forecast else "live",
            "freshness": "fresh",
            "confidence": 0.9,
            "fallback_used": False,
        },
    }


@pytest.fixture
def stub_v3_ssr_telemetry(monkeypatch):
    """Patch application boundaries (not HTML/rendering or the cardio calculator)."""
    async def current(_self, lat, lon):
        return _payload(lat, lon, datetime.now(timezone.utc))

    async def forecast(_self, lat, lon, hours=24):
        now = datetime.now(timezone.utc)
        return [_payload(lat, lon, now + timedelta(hours=i + 1), forecast=True) for i in range(hours)]

    async def cardio(city_key):
        city = get_cities_mapping()[city_key]
        # Siberian region display is still exercised with realistic, synthetic cold weather.
        weather = dict(WEATHER)
        if city_key == "novosibirsk":
            weather.update(temperature=-18.0, apparent_temperature=-20.0)
        return analyze_city_cardio(
            city_key=city_key,
            city_name=city["name"],
            region=city.get("region"),
            current_aqi=30,
            pollutants=dict(POLLUTANTS),
            weather_data=weather,
            hourly_forecast=[],
        )

    monkeypatch.setattr(WebAppService, "get_current_data", current)
    monkeypatch.setattr(WebAppService, "get_forecast_data", forecast)
    monkeypatch.setattr(WebAppService, "get_history_data", AsyncMock(return_value={"items": [], "total": 0}))
    monkeypatch.setattr(WebAppService, "get_trends_data", AsyncMock(return_value={"points": [], "summary": None}))
    monkeypatch.setattr(WebAppService, "check_health", AsyncMock(return_value={"status": "healthy", "reachable": True}))
    monkeypatch.setattr("application.web.pages.query_national_ranking", AsyncMock(return_value=None))
    monkeypatch.setattr("application.queries.cardio.get_city_cardio_analysis", cardio)
