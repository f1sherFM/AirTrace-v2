"""Query handlers for outdoor cardio and running analytics in AirTrace v3.4."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from fastapi import HTTPException

from core.settings import get_cities_mapping
from domain.cardio import CardioAnalysisReport, OPEN_METEO_WEATHER_CODES, analyze_city_cardio
from infrastructure.integrations.open_meteo_weather import open_meteo_weather_service
from application.queries.data_quality import as_utc, finite_number, is_verified_air_quality
from application.queries.readonly import query_current_air_quality, query_forecast_air_quality
from utils import MOSCOW_TZ

logger = logging.getLogger(__name__)


def _valid_weather(data: Any, *, current: bool) -> bool:
    if not isinstance(data, dict):
        return False
    fields = ("temperature", "apparent_temperature", "precipitation", "weather_code", "wind_speed")
    if current:
        fields += ("wind_gusts",)
    if not all(finite_number(data.get(field)) for field in fields):
        return False
    if any(data[field] < 0 for field in fields if field in ("precipitation", "wind_speed", "wind_gusts", "weather_code")):
        return False
    return int(data["weather_code"]) == data["weather_code"] and data["weather_code"] in OPEN_METEO_WEATHER_CODES


async def get_city_cardio_analysis(city_key: str) -> CardioAnalysisReport:
    """Fetch verified telemetry and join air/weather forecasts by absolute time."""
    cities = get_cities_mapping()
    norm_key = city_key.strip().lower()
    if norm_key not in cities:
        raise KeyError(f"City '{city_key}' not found in catalog")
    city = cities[norm_key]
    lat = float(city["lat"])
    lon = float(city["lon"])

    # The legacy air API begins at the Moscow calendar day's midnight. Fetch
    # two days, then retain only the upcoming matched 24 UTC hours below.
    current_air, forecast_air, weather = await asyncio.gather(
        query_current_air_quality(lat=lat, lon=lon),
        query_forecast_air_quality(lat=lat, lon=lon, hours=48),
        open_meteo_weather_service.get_weather(lat=lat, lon=lon),
        return_exceptions=True,
    )
    now = datetime.now(timezone.utc)
    if not is_verified_air_quality(current_air, now=now):
        raise HTTPException(503, "Проверенные текущие данные о воздухе недоступны")
    if not isinstance(weather, dict):
        raise HTTPException(503, "Проверенные текущие данные о погоде недоступны")
    weather_data = weather.get("current")
    current_at = as_utc(weather_data.get("timestamp")) if isinstance(weather_data, dict) else None
    if (not _valid_weather(weather_data, current=True) or current_at is None
            or not now - timedelta(hours=1) <= current_at <= now + timedelta(minutes=15)):
        raise HTTPException(503, "Проверенные текущие данные о погоде недоступны")

    first_hour = now.replace(minute=0, second=0, microsecond=0)
    end_hour = first_hour + timedelta(hours=24)
    hourly_weather = {}
    for item in weather.get("hourly", []):
        if not _valid_weather(item, current=False):
            continue
        instant = as_utc(item.get("timestamp"))
        if instant is not None and first_hour <= instant < end_hour:
            hourly_weather[instant] = item

    matched = {}
    if isinstance(forecast_air, list):
        for item in forecast_air:
            if not is_verified_air_quality(item, forecast=True, now=now):
                continue
            instant = as_utc(item.timestamp, naive_timezone=MOSCOW_TZ)
            if instant not in hourly_weather:
                continue
            weather_item = hourly_weather[instant]
            matched[instant] = {
                "timestamp": instant.isoformat(),
                "aqi": item.aqi.value,
                "pm25": item.pollutants.pm2_5,
                "temperature": weather_item["temperature"],
                "apparent_temperature": weather_item["apparent_temperature"],
                "precipitation": weather_item["precipitation"],
                "weather_code": weather_item["weather_code"],
                "wind_speed": weather_item["wind_speed"],
                "nmu_active": str(item.nmu_risk).lower() in ("medium", "high", "alert", "critical", "active"),
            }
    hourly_forecast = [matched[key] for key in sorted(matched)]
    return analyze_city_cardio(
        city_key=norm_key,
        city_name=city["name"],
        region=city.get("region"),
        current_aqi=current_air.aqi.value,
        pollutants=current_air.pollutants.model_dump(),
        weather_data=weather_data,
        hourly_forecast=hourly_forecast,
        nmu_active=str(current_air.nmu_risk).lower() in ("medium", "high", "alert", "critical", "active"),
    )
