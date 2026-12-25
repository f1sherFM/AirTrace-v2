"""Conservative provenance checks for v3 health-oriented advice and rankings."""

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

from utils import MOSCOW_TZ


def as_utc(value: Any, *, naive_timezone=timezone.utc) -> datetime | None:
    """Normalize an upstream timestamp, applying the known provider zone when naive."""
    try:
        timestamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=naive_timezone)
        return timestamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def is_verified_air_quality(payload: Any, *, forecast: bool = False, now: datetime | None = None) -> bool:
    """Reject synthetic, stale, invalid or unqualified measurements before providing advice."""
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump()
    if not isinstance(payload, Mapping):
        return False
    metadata = payload.get("metadata")
    if not isinstance(metadata, Mapping):
        return False
    if (metadata.get("data_source") != ("forecast" if forecast else "live")
            or metadata.get("freshness") != "fresh"
            or metadata.get("fallback_used") is not False):
        return False
    confidence = metadata.get("confidence")
    if not finite_number(confidence) or not 0.5 <= confidence <= 1:
        return False
    aqi = payload.get("aqi")
    pollutants = payload.get("pollutants")
    if not isinstance(aqi, Mapping) or not isinstance(pollutants, Mapping):
        return False
    score = aqi.get("value")
    if not finite_number(score) or int(score) != score or not 0 <= score <= 500:
        return False
    # Missing particulate channels can understate risk even with a clean AQI.
    if not all(finite_number(pollutants.get(key)) and pollutants[key] >= 0
               for key in ("pm2_5", "pm10")):
        return False
    timestamp = as_utc(payload.get("timestamp"), naive_timezone=MOSCOW_TZ if forecast else timezone.utc)
    if timestamp is None:
        return False
    now = now or datetime.now(timezone.utc)
    return forecast or now - timedelta(minutes=30) <= timestamp <= now + timedelta(minutes=5)
