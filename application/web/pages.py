"""View-model builders for the Python SSR layer."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from types import SimpleNamespace
from typing import Any, Optional

from application.queries.data_quality import as_utc, is_verified_air_quality
from application.queries.ranking import query_national_ranking, record_city_ranking_snapshot
from core.settings import get_cities_mapping
from fastapi import HTTPException
from domain.advisory import generate_activity_advisories
from utils import MOSCOW_TZ, format_russian_timestamp

from .service import WebAppService

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_RUSSIAN_MONTHS = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}

_RUSSIAN_WEEKDAYS = {
    0: "понедельник",
    1: "вторник",
    2: "среда",
    3: "четверг",
    4: "пятница",
    5: "суббота",
    6: "воскресенье",
}


async def _health_context(service: WebAppService) -> dict[str, Any]:
    health = await service.check_health()
    return {
        "api_status": health.get("public_status", health.get("status", "degraded")),
        "api_reachable": bool(health.get("reachable", False)),
    }


def _normalize_pollutants(payload: dict[str, Any]) -> dict[str, Any]:
    pollutants = dict(payload.get("pollutants") or {})
    for key in ("pm2_5", "pm10", "no2", "so2", "o3"):
        pollutants.setdefault(key, None)
    return pollutants


def _metadata_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    metadata = dict(payload.get("metadata") or {})
    metadata.setdefault("data_source", payload.get("data_source", "live"))
    metadata.setdefault("freshness", payload.get("freshness", "unknown"))
    metadata.setdefault("confidence", payload.get("confidence", 0.0))
    metadata.setdefault("confidence_explanation", payload.get("confidence_explanation"))
    metadata.setdefault("fallback_used", payload.get("fallback_used", False))
    metadata.setdefault("cache_age_seconds", payload.get("cache_age_seconds"))
    return metadata


def build_explainability(payload: dict[str, Any]) -> dict[str, Any]:
    metadata = _metadata_from_payload(payload)
    return {
        "source": metadata.get("data_source", "unknown"),
        "freshness": metadata.get("freshness", "unknown"),
        "confidence": metadata.get("confidence", 0.0),
        "confidence_explanation": metadata.get("confidence_explanation"),
        "fallback_used": metadata.get("fallback_used", False),
        "cache_age_seconds": metadata.get("cache_age_seconds"),
    }


def _format_cache_age_label(cache_age_seconds: Any) -> Optional[str]:
    if cache_age_seconds is None:
        return None
    try:
        total_seconds = max(0, int(float(cache_age_seconds)))
    except (TypeError, ValueError):
        return None

    if total_seconds < 60:
        return f"кэш обновлялся {total_seconds} сек. назад"

    total_minutes = total_seconds // 60
    if total_minutes < 60:
        return f"кэш обновлялся {total_minutes} мин. назад"

    total_hours = total_minutes // 60
    return f"кэш обновлялся {total_hours} ч. назад"


def build_data_status_notice(payload: dict[str, Any]) -> Optional[dict[str, str]]:
    explainability = build_explainability(payload)
    source = str(explainability.get("source") or "unknown").strip().lower()
    freshness = str(explainability.get("freshness") or "unknown").strip().lower()
    confidence = float(explainability.get("confidence") or 0.0)
    fallback_used = bool(explainability.get("fallback_used"))
    cache_age_label = _format_cache_age_label(explainability.get("cache_age_seconds"))

    if freshness == "expired":
        detail = "Источник временно ограничен, поэтому страница показывает более старые данные."
        if cache_age_label:
            detail = f"{detail} Последнее сохранение: {cache_age_label}."
        return {
            "tone": "critical",
            "title": "Данные заметно устарели",
            "body": detail,
        }

    if fallback_used or source == "fallback" or freshness == "stale":
        detail = "Внешний источник сейчас отвечает нестабильно, поэтому показаны последние сохранённые данные."
        if cache_age_label:
            detail = f"{detail} Последнее сохранение: {cache_age_label}."
        return {
            "tone": "warning",
            "title": "Данные временно ограничены",
            "body": detail,
        }

    if freshness == "unknown" or source == "unknown":
        return {
            "tone": "info",
            "title": "Источник данных уточняется",
            "body": "Страница работает, но происхождение и свежесть текущих данных пока подтверждены не полностью.",
        }

    if confidence < 0.5:
        return {
            "tone": "info",
            "title": "Данные доступны, но уверенность ниже обычной",
            "body": "Показатели получены успешно, но система оценивает их надёжность ниже стандартного уровня.",
        }

    return None


def normalize_current_payload(payload: dict[str, Any], *, lat: float, lon: float) -> dict[str, Any]:
    normalized = dict(payload or {})
    raw_aqi = normalized.get("aqi")
    if isinstance(raw_aqi, dict):
        aqi = dict(raw_aqi)
    else:
        aqi = {"value": raw_aqi if raw_aqi is not None else 0}
    aqi.setdefault("value", 0)
    aqi.setdefault("category", "Нет данных")
    aqi.setdefault("color", "#FFFFFF")
    aqi.setdefault("description", "Описание AQI пока недоступно")
    normalized["aqi"] = aqi
    normalized["location"] = normalized.get("location") or {"latitude": lat, "longitude": lon}
    normalized["pollutants"] = _normalize_pollutants(normalized)
    normalized.setdefault("timestamp", _utc_now_iso())
    normalized.setdefault("recommendations", "Рекомендации пока недоступны")
    normalized.setdefault("nmu_risk", "low")
    normalized.setdefault("health_warnings", [])
    normalized["metadata"] = _metadata_from_payload(normalized)
    return normalized


def _forecast_timestamp(payload: dict[str, Any]) -> Optional[datetime]:
    return as_utc(payload.get("timestamp"), naive_timezone=MOSCOW_TZ)


def _forecast_bounds(now: datetime, hours: int) -> tuple[datetime, datetime, int]:
    """Legacy v2 starts at Moscow midnight; request enough to reach the chosen horizon."""
    start = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    legacy_hours = min(168, start.astimezone(MOSCOW_TZ).hour + hours)
    return start, start + timedelta(hours=hours), legacy_hours


def normalize_forecast_payload(
    items: list[dict[str, Any]], *, lat: float, lon: float, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """Select unique timestamps inside the requested hours before presenting results."""
    normalized: dict[datetime, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        timestamp = _forecast_timestamp(item)
        if timestamp is None or not start <= timestamp < end:
            continue
        # A duplicate invalid value must never replace a verified measurement.
        verified = is_verified_air_quality(item, forecast=True)
        if timestamp in normalized and (normalized[timestamp]["verified"] or not verified):
            continue
        value = normalize_current_payload(item, lat=lat, lon=lon)
        value["timestamp"] = timestamp.isoformat()
        value["verified"] = verified
        normalized[timestamp] = value
    return [normalized[ts] for ts in sorted(normalized)[:int((end - start).total_seconds() // 3600)]]


def normalize_history_payload(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items or []:
        record = dict(item)
        raw_timestamp = record.get("timestamp", record.get("snapshot_hour_utc", _utc_now_iso()))
        try:
            parsed_timestamp = datetime.fromisoformat(str(raw_timestamp).replace("Z", "+00:00"))
            record["timestamp"] = format_russian_timestamp(parsed_timestamp)
        except (TypeError, ValueError, AttributeError):
            record["timestamp"] = str(raw_timestamp)
        record.setdefault("aqi", 0)
        record.setdefault("anomaly_detected", False)
        record.setdefault("anomaly_type", None)
        record["metadata"] = _metadata_from_payload(record)
        normalized.append(record)
    return normalized


def _format_forecast_day_label(timestamp: str) -> str:
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(MOSCOW_TZ)
        month = _RUSSIAN_MONTHS.get(dt.month, str(dt.month))
        weekday = _RUSSIAN_WEEKDAYS.get(dt.weekday(), "")
        return f"{dt.day} {month}, {weekday}"
    except (TypeError, ValueError, AttributeError):
        return "Неизвестный день"


def group_forecast_by_day(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[SimpleNamespace] = []
    current_day: Optional[str] = None
    current_group: Optional[SimpleNamespace] = None

    for item in items or []:
        timestamp = item.get("timestamp")
        try:
            dt = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).astimezone(MOSCOW_TZ)
            day_key = dt.date().isoformat()
        except (TypeError, ValueError, AttributeError):
            day_key = "unknown"

        if day_key != current_day:
            current_day = day_key
            current_group = SimpleNamespace(
                day_key=day_key,
                day_label=_format_forecast_day_label(str(timestamp)),
                items=[],
                entries=[],
            )
            groups.append(current_group)

        if current_group is not None:
            current_group.items.append(item)
            current_group.entries.append(item)

    return groups


async def _safe_trends_data(service: WebAppService, **kwargs: Any) -> dict[str, Any]:
    try:
        return await service.get_trends_data(**kwargs)
    except Exception as exc:
        return {
            "summary": None,
            "points": [],
            "unavailable": True,
            "error": str(exc),
        }


async def build_index_context(*, request: Any, service: WebAppService) -> dict[str, Any]:
    health_context = await _health_context(service)
    ranking = None
    try:
        ranking = await query_national_ranking()
    except Exception as exc:
        logger.debug("Failed to query national ranking for index page: %s", exc, exc_info=True)
        ranking = None

    cities_map = get_cities_mapping()
    cities_map_data = [
        {
            "key": key,
            "name": city.get("name", key),
            "region": city.get("region"),
            "lat": float(city.get("lat", 0.0)),
            "lon": float(city.get("lon", 0.0)),
            "is_major": bool(city.get("is_major", False)),
        }
        for key, city in cities_map.items()
    ]

    return {
        "request": request,
        "cities": cities_map,
        "cities_map_json": cities_map_data,
        "ranking": ranking,
        **health_context,
        "title": "AirTrace RU - Мониторинг качества воздуха",
    }


async def build_city_page_context(
    *,
    request: Any,
    service: WebAppService,
    city_key: str,
    city: dict[str, Any],
    is_custom: bool = False,
    forecast_hours: int = 24,
) -> dict[str, Any]:
    lat = float(city["lat"])
    lon = float(city["lon"])
    now = datetime.now(timezone.utc)
    forecast_start, forecast_end, legacy_hours = _forecast_bounds(now, forecast_hours)
    current_raw, forecast_raw, history_raw, trends_raw, health_context = await asyncio.gather(
        service.get_current_data(lat, lon),
        service.get_forecast_data(lat, lon, hours=legacy_hours),
        service.get_history_data(
            city_key="" if is_custom else city_key,
            lat=lat,
            lon=lon,
            range_preset="24h",
            page_size=48,
        ),
        _safe_trends_data(
            service,
            city_key="" if is_custom else city_key,
            lat=lat if is_custom else None,
            lon=lon if is_custom else None,
            range_preset="7d",
        ),
        _health_context(service),
    )
    current_verified = is_verified_air_quality(current_raw)
    current = normalize_current_payload(current_raw, lat=lat, lon=lon)
    forecast = normalize_forecast_payload(forecast_raw, lat=lat, lon=lon, start=forecast_start, end=forecast_end)
    forecast_groups = group_forecast_by_day(forecast)
    history_items = normalize_history_payload((history_raw or {}).get("items", [])[:12])
    explainability = build_explainability(current)
    data_status_notice = build_data_status_notice(current)
    if current_verified and not is_custom and city_key:
        try:
            record_city_ranking_snapshot(
                key=city_key,
                name=city.get("name", city_key),
                lat=lat,
                lon=lon,
                aqi=current.get("aqi", {}).get("value", 0),
                aqi_category=current.get("aqi", {}).get("category", ""),
                aqi_color=current.get("aqi", {}).get("color", "#00E400"),
                region=city.get("region"),
                nmu_level=current.get("nmu_risk") or "none",
                pm2_5=current.get("pollutants", {}).get("pm2_5") if isinstance(current.get("pollutants"), dict) else None,
                observed_at=current.get("timestamp"),
            )
        except Exception as exc:
            logger.debug("Failed to record city ranking snapshot for %s: %s", city_key, exc, exc_info=True)
    advisory = generate_activity_advisories(
        aqi_value=current.get("aqi", {}).get("value", 0),
        aqi_category=current.get("aqi", {}).get("category", "Хорошо"),
        nmu_level=current.get("nmu_risk") or "none",
        pollutants=current.get("pollutants"),
        weather=current.get("weather"),
        data_available=current_verified,
        generated_at=now,
    )
    cardio_report = None
    if current_verified and not is_custom and city_key:
        try:
            from application.queries.cardio import get_city_cardio_analysis
            cardio_report = await get_city_cardio_analysis(city_key)
        except Exception as exc:
            logger.debug("Failed to get cardio analysis for city %s: %s", city_key, exc, exc_info=True)

    return {
        "request": request,
        "cities": get_cities_mapping(),
        "current_city": city,
        "city_key": city_key,
        "data": current,
        "current_verified": current_verified,
        "advisory": advisory,
        "cardio_report": cardio_report,
        "forecast": forecast,
        "forecast_groups": forecast_groups,
        "forecast_chart_data": [
            {
                "time": _forecast_timestamp(hour).astimezone(MOSCOW_TZ).strftime("%d.%m %H:%M"),
                "timestamp": _forecast_timestamp(hour).isoformat(),
                "aqi": hour["aqi"]["value"],
                "category": hour["aqi"]["category"],
                "pm25": hour["pollutants"]["pm2_5"],
            }
            for hour in forecast if hour["verified"]
        ],
        "selected_forecast_hours": forecast_hours,
        "verified_forecast_count": sum(hour["verified"] for hour in forecast),
        "history": history_items,
        "trends": trends_raw,
        "trend_summary": (trends_raw or {}).get("summary"),
        "explainability": explainability,
        "data_status_notice": data_status_notice,
        **health_context,
        "title": f"AirTrace RU - {city['name']}",
        "is_custom": is_custom,
    }


async def build_history_page_context(
    *,
    request: Any,
    service: WebAppService,
    city_key: str,
    city: dict[str, Any],
    range_preset: str,
    is_custom: bool = False,
) -> dict[str, Any]:
    lat = float(city["lat"])
    lon = float(city["lon"])
    history_raw, current_raw, health_context = await asyncio.gather(
        service.get_history_data(
            city_key="" if is_custom else city_key,
            lat=lat,
            lon=lon,
            range_preset=range_preset,
            page_size=200,
        ),
        service.get_current_data(lat, lon),
        _health_context(service),
    )
    current = normalize_current_payload(current_raw, lat=lat, lon=lon)
    return {
        "request": request,
        "cities": get_cities_mapping(),
        "current_city": city,
        "city_key": city_key,
        "selected_range": range_preset,
        "history_records": normalize_history_payload((history_raw or {}).get("items", [])),
        "explainability": build_explainability(current),
        "title": f"История - {city['name']}",
        **health_context,
        "is_custom": is_custom,
    }


async def build_trends_page_context(
    *,
    request: Any,
    service: WebAppService,
    city_key: str,
    city: dict[str, Any],
    range_preset: str,
    is_custom: bool = False,
) -> dict[str, Any]:
    lat = float(city["lat"])
    lon = float(city["lon"])
    trends, current_raw, health_context = await asyncio.gather(
        service.get_trends_data(
            city_key="" if is_custom else city_key,
            lat=lat if is_custom else None,
            lon=lon if is_custom else None,
            range_preset=range_preset,
        ),
        service.get_current_data(lat, lon),
        _health_context(service),
    )
    current = normalize_current_payload(current_raw, lat=lat, lon=lon)
    return {
        "request": request,
        "cities": get_cities_mapping(),
        "current_city": city,
        "city_key": city_key,
        "selected_range": range_preset,
        "trend_payload": trends,
        "explainability": build_explainability(current),
        "title": f"Тренды - {city['name']}",
        **health_context,
        "is_custom": is_custom,
    }


async def build_compare_page_context(
    *,
    request: Any,
    service: WebAppService,
    city_keys: list[str],
) -> dict[str, Any]:
    cities = get_cities_mapping()
    selected = list(dict.fromkeys(key for key in city_keys if key in cities))[:4]
    if not selected:
        selected = ["moscow", "spb"]

    health_context = await _health_context(service)
    cards: list[dict[str, Any]] = []
    series_colors = ["#2dd4bf", "#fbbf24", "#a78bfa", "#38bdf8"]
    now = datetime.now(timezone.utc)
    forecast_start, forecast_end, legacy_hours = _forecast_bounds(now, 24)

    for idx, key in enumerate(selected):
        city = cities[key]
        current_raw, forecast_raw, trends_raw = await asyncio.gather(
            service.get_current_data(city["lat"], city["lon"]),
            service.get_forecast_data(city["lat"], city["lon"], hours=legacy_hours),
            service.get_trends_data(city_key=key, range_preset="7d"),
            return_exceptions=True,
        )
        if isinstance(current_raw, Exception):
            logger.debug("Failed to fetch current air data for compare city %s: %s", key, current_raw, exc_info=current_raw)
            current_raw = {}
        is_available = is_verified_air_quality(current_raw)

        if isinstance(forecast_raw, Exception):
            forecast_raw = []
        if isinstance(trends_raw, Exception):
            trends_raw = {}

        current = normalize_current_payload(current_raw, lat=city["lat"], lon=city["lon"])
        
        # Build v3 lifestyle advisory only if data is available
        if is_available:
            advisories = generate_activity_advisories(
                aqi_value=current.get("aqi", {}).get("value", 0),
                aqi_category=current.get("aqi", {}).get("category", "Хорошо"),
                nmu_level=current.get("nmu_risk") or "none",
                pollutants=current.get("pollutants") if isinstance(current.get("pollutants"), dict) else {},
                weather=current.get("weather") if isinstance(current.get("weather"), dict) else {},
                generated_at=now,
            )
        else:
            advisories = None

        forecast_points = [
            {
                "timestamp": item["timestamp"],
                "time": _forecast_timestamp(item).astimezone(MOSCOW_TZ).strftime("%d.%m %H:%M"),
                "aqi": int(item["aqi"]["value"]),
            }
            for item in normalize_forecast_payload(
                forecast_raw, lat=city["lat"], lon=city["lon"], start=forecast_start, end=forecast_end
            ) if item["verified"]
        ]

        cards.append(
            {
                "city_key": key,
                "city": city,
                "current": current,
                "is_available": is_available,
                "advisories": advisories,
                "forecast_points": forecast_points,
                "series_color": series_colors[idx % len(series_colors)],
                "trend_payload": trends_raw,
                "explainability": build_explainability(current),
            }
        )

    # Do not crown a city from missing/stale readings, or compare a sample of one.
    valid_cards = [card for card in cards if card["is_available"]]
    verdict = None
    if len(valid_cards) >= 2:
        cleanest = min(valid_cards, key=lambda card: card["current"]["aqi"]["value"])
        highest = max(valid_cards, key=lambda card: card["current"]["aqi"]["value"])
        min_val = cleanest["current"]["aqi"]["value"]
        max_val = highest["current"]["aqi"]["value"]
        diff_pct = round(((max_val - min_val) / max(max_val, 1)) * 100) if max_val > min_val else 0
        if min_val != max_val:
            summary = (
                f"Самый низкий подтверждённый AQI — в г. {cleanest['city']['name']} ({min_val}). "
                f"Самый высокий — в г. {highest['city']['name']} ({max_val}). "
                f"Разница индексов: {max_val - min_val} пунктов."
            )
        else:
            summary = f"Подтверждённые индексы AQI совпадают ({min_val})."
        verdict = {
            "cleanest_city": cleanest["city"]["name"],
            "cleanest_key": cleanest["city_key"],
            "cleanest_aqi": min_val,
            "cleanest_color": cleanest["current"]["aqi"]["color"],
            "highest_city": highest["city"]["name"],
            "highest_aqi": max_val,
            "diff_pct": diff_pct,
            "tied": min_val == max_val,
            "summary": summary,
            "has_nmu_risk": any(c["current"].get("nmu_risk") in ("medium", "high", "alert", "critical", "active") for c in valid_cards),
        }

    # Format multi-series forecast for interactive SVG overlay
    compare_series = [
        {
            "key": card["city_key"],
            "name": card["city"]["name"],
            "color": card["series_color"],
            "current_aqi": card["current"]["aqi"]["value"] if card["is_available"] else None,
            "points": card["forecast_points"],
        }
        for card in cards
    ]

    all_cities_flat = [
        {"key": k, "name": c["name"], "region": c.get("region", "")}
        for k, c in cities.items()
    ]

    return {
        "request": request,
        "cities": cities,
        "all_cities_json": all_cities_flat,
        "compare_cards": cards,
        "selected_cities": selected,
        "comparison_verdict": verdict,
        "comparison_available_count": len(valid_cards),
        "compare_forecast_json": compare_series,
        "title": "Сравнение городов",
        **health_context,
    }


async def build_alerts_page_context(
    *,
    request: Any,
    service: WebAppService,
    flash_status: Optional[str] = None,
    flash_message: Optional[str] = None,
) -> dict[str, Any]:
    subscriptions, health_context = await asyncio.gather(
        service.list_alert_rules(),
        _health_context(service),
    )
    flash = None
    if flash_status and flash_message:
        flash = {"status": flash_status, "message": flash_message}
    helper_cards = [
        {
            "title": "AQI = 0 для smoke test",
            "body": "Порог AQI = 0 удобен для первичной проверки доставки. Потом верни рабочий порог, чтобы не получать лишние уведомления.",
        },
        {
            "title": "Cooldown не равен расписанию",
            "body": "Cooldown задаёт минимальный интервал между повторными отправками. Он не означает, что сообщение будет приходить каждые N минут.",
        },
        {
            "title": "Тихие часы по Москве",
            "body": "Поля «Тихий час» считаются по московскому времени (МСК), даже если вы находитесь в другом часовом поясе.",
        },
        {
            "title": "Как получить chat_id",
            "body": "Сначала напиши боту в Telegram, затем используй свой chat_id в поле chat_id. Без этого уведомление некуда доставлять.",
        },
    ]
    return {
        "request": request,
        "cities": get_cities_mapping(),
        "rules": subscriptions,
        "flash": flash,
        "helper_cards": helper_cards,
        **health_context,
        "title": "AirTrace RU - Подписки на уведомления",
    }


async def build_running_page_context(
    *,
    request: Any,
    service: WebAppService,
    city_key: str = "moscow",
) -> dict[str, Any]:
    """Build view context for the dedicated Outdoor Cardio & Running/Walking Dashboard (v3.5)."""
    from application.queries.cardio import get_city_cardio_analysis

    cities_map = get_cities_mapping()
    norm_key = (city_key or "moscow").strip().lower()
    if norm_key not in cities_map:
        raise HTTPException(status_code=404, detail="Город не найден в каталоге")

    current_city = cities_map[norm_key]
    health_context = await _health_context(service)

    try:
        report = await get_city_cardio_analysis(norm_key)
    except Exception as exc:
        logger.error("Error generating cardio analysis for %s: %s", norm_key, exc, exc_info=True)
        report = None

    all_cities = sorted(
        [
            {
                "key": k,
                "name": v.get("name", k),
                "region": v.get("region", "РФ"),
                "is_major": bool(v.get("is_major", False)),
            }
            for k, v in cities_map.items()
        ],
        key=lambda c: c["name"],
    )

    timeline_points = [item.model_dump(mode="json") for item in report.hourly_timeline] if report else []

    return {
        "request": request,
        "cities": cities_map,
        "all_cities": all_cities,
        "current_city": current_city,
        "city_key": norm_key,
        "report": report,
        "timeline_json": json.dumps(timeline_points, ensure_ascii=False),
        "title": f"AirTrace — Бег и ходьба: {current_city['name']} | RunScore и Зелёные окна",
        **health_context,
    }

