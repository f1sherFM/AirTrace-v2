"""Open-Meteo Weather API integration for cardio and outdoor environmental context in AirTrace v3.4."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from math import isfinite
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from http_transport import create_external_async_client
from domain.cardio import OPEN_METEO_WEATHER_CODES

logger = logging.getLogger(__name__)

# In-memory weather cache: key -> (timestamp, payload)
_WEATHER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_WEATHER_CACHE_TTL = 600  # 10 minutes


class OpenMeteoWeatherService:
    """Async service to fetch weather, temperature, precipitation, and wind from Open-Meteo."""

    def __init__(self, base_url: str = "https://api.open-meteo.com/v1/forecast"):
        self.base_url = base_url
        self.client = self._new_client()

    @staticmethod
    def _new_client():
        return create_external_async_client(
            max_connections=10,
            max_keepalive_connections=5,
            connect_timeout=6.0,
            read_timeout=15.0,
        )

    def _cache_key(self, lat: float, lon: float) -> str:
        return f"{lat:.2f}:{lon:.2f}"

    async def get_weather(self, lat: float, lon: float) -> Dict[str, Any]:
        """Fetch current weather and 24h hourly forecast from Open-Meteo."""
        key = self._cache_key(lat, lon)
        now = time.time()
        if key in _WEATHER_CACHE:
            cached_at, data = _WEATHER_CACHE[key]
            if now - cached_at < _WEATHER_CACHE_TTL:
                return self._select_hourly_window(data)

        params = {
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_gusts_10m,relative_humidity_2m",
            "hourly": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,relative_humidity_2m",
            "forecast_days": 2,
            "timezone": "GMT",
        }

        try:
            if self.client.is_closed:
                self.client = self._new_client()
            resp = await self.client.get(self.base_url, params=params)
            resp.raise_for_status()
            raw = resp.json()
            processed = self._process_weather_payload(raw)
            _WEATHER_CACHE[key] = (now, processed)
            return self._select_hourly_window(processed)
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            # Never substitute typical seasonal weather for observed conditions.
            logger.warning("Open-Meteo weather unavailable (%s)", type(exc).__name__)
            raise

    @staticmethod
    def _time_utc(value: Any) -> datetime:
        timestamp = datetime.fromisoformat(value)
        return timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp.astimezone(timezone.utc)

    @staticmethod
    def _validated_item(raw: Dict[str, Any], *, current: bool) -> Dict[str, Any]:
        fields = {
            "temperature": "temperature_2m", "apparent_temperature": "apparent_temperature",
            "precipitation": "precipitation", "weather_code": "weather_code",
            "wind_speed": "wind_speed_10m",
        }
        if current:
            fields["wind_gusts"] = "wind_gusts_10m"
        item = {}
        for name, key in fields.items():
            value = raw.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
                raise ValueError(f"Missing or invalid Open-Meteo field: {key}")
            if name in ("precipitation", "wind_speed", "wind_gusts", "weather_code") and value < 0:
                raise ValueError(f"Invalid Open-Meteo field: {key}")
            if name == "weather_code" and (int(value) != value or value not in OPEN_METEO_WEATHER_CODES):
                raise ValueError("Invalid Open-Meteo weather code")
            item[name] = value
        return item

    def _process_weather_payload(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        current_data = raw.get("current", {})
        hourly_data = raw.get("hourly", {})
        times = hourly_data.get("time", [])
        now = datetime.now(timezone.utc)
        current_at = self._time_utc(current_data.get("time"))
        if not now - timedelta(hours=1) <= current_at <= now + timedelta(minutes=15):
            raise ValueError("Open-Meteo current weather is not recent")
        current = self._validated_item(current_data, current=True)
        current["timestamp"] = current_at.isoformat()
        first_hour = now.replace(minute=0, second=0, microsecond=0)
        hourly_items = []
        for i, raw_timestamp in enumerate(times):
            try:
                timestamp = self._time_utc(raw_timestamp)
                # Retain one extra hour for cache hits across the hour boundary.
                if not first_hour <= timestamp < first_hour + timedelta(hours=25):
                    continue
                source_item = {key: values[i] for key, values in hourly_data.items()
                               if key != "time" and isinstance(values, list) and i < len(values)}
                item = self._validated_item(source_item, current=False)
                item["timestamp"] = timestamp.isoformat()
                hourly_items.append(item)
            except (TypeError, ValueError, OverflowError):
                logger.debug("Skipping incomplete Open-Meteo forecast hour", exc_info=True)
        return {"current": current, "hourly": hourly_items}

    def _select_hourly_window(self, data: Dict[str, Any]) -> Dict[str, Any]:
        start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(hours=24)
        return {
            **data,
            "hourly": [item for item in data["hourly"]
                       if start <= self._time_utc(item["timestamp"]) < end],
        }

    async def close(self):
        await self.client.aclose()


# Global singleton instance
open_meteo_weather_service = OpenMeteoWeatherService()
