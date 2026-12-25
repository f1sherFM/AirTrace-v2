"""Query service for Russian cities air quality ranking and analytics in AirTrace v3."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import Any, List, Optional
from pydantic import BaseModel, Field

from application.queries.readonly import query_current_air_quality
from application.queries.data_quality import as_utc, is_verified_air_quality, finite_number
from domain.aqi.calculator import AQICalculator
from core.settings import load_cities_config

logger = logging.getLogger(__name__)


class CityRankingItem(BaseModel):
    key: str
    name: str
    region: Optional[str] = None
    lat: float
    lon: float
    aqi: int
    aqi_category: str
    aqi_color: str
    nmu_level: str
    dominant_pollutant: Optional[str] = None
    pm2_5: Optional[float] = None


class NationalOverviewResponse(BaseModel):
    timestamp: str
    cities_count: int
    average_aqi: Optional[float] = None
    cleanest_cities: List[CityRankingItem] = Field(default_factory=list)
    attention_cities: List[CityRankingItem] = Field(default_factory=list)
    all_rankings: List[CityRankingItem] = Field(default_factory=list)
    summary: str


# TODO: Migrate _CITY_SNAPSHOTS_CACHE to Redis for multi-worker production and restart persistence.
# In-memory snapshot cache for real measurements (key -> (timestamp, CityRankingItem))
_CITY_SNAPSHOTS_CACHE: dict[str, tuple[float, CityRankingItem]] = {}
SNAPSHOT_CACHE_TTL_SECONDS = 1800  # 30 minutes
SNAPSHOT_CACHE_MAX_ENTRIES = 128
_RANKING_WARMUP_TASK: asyncio.Task | None = None


def _store_snapshot(key: str, item: CityRankingItem, observed_at: Any) -> None:
    now = time.time()
    observed = as_utc(observed_at) if observed_at is not None else datetime.now(timezone.utc)
    if observed is None:
        return
    timestamp = min(now, observed.timestamp())
    if now - timestamp >= SNAPSHOT_CACHE_TTL_SECONDS:
        return
    existing = _CITY_SNAPSHOTS_CACHE.get(key)
    if existing is not None and existing[0] >= timestamp:
        return
    if len(_CITY_SNAPSHOTS_CACHE) >= SNAPSHOT_CACHE_MAX_ENTRIES and key not in _CITY_SNAPSHOTS_CACHE:
        oldest_key = min(_CITY_SNAPSHOTS_CACHE, key=lambda k: _CITY_SNAPSHOTS_CACHE[k][0])
        _CITY_SNAPSHOTS_CACHE.pop(oldest_key, None)
    _CITY_SNAPSHOTS_CACHE[key] = (timestamp, item)


def record_city_ranking_snapshot(
    key: str,
    name: str,
    lat: float,
    lon: float,
    aqi: int,
    aqi_category: str,
    aqi_color: str,
    region: Optional[str] = None,
    nmu_level: str = "none",
    pm2_5: Optional[float] = None,
    observed_at: str | datetime | None = None,
) -> None:
    """Record a verified live measurement into the ranking cache."""
    item = CityRankingItem(
        key=key,
        name=name,
        region=region,
        lat=lat,
        lon=lon,
        aqi=aqi,
        aqi_category=aqi_category,
        aqi_color=aqi_color,
        nmu_level=nmu_level,
        pm2_5=pm2_5,
    )
    _store_snapshot(key, item, observed_at)


# Focused set of major industrial and geographic centers for quick live ranking
RANKING_CITY_KEYS = [
    "moscow", "spb", "novosibirsk", "ekaterinburg", "kazan",
    "nizhny", "chelyabinsk", "krasnoyarsk", "samara", "ufa",
    "rostov", "omsk", "krasnodar", "magnitogorsk", "surgut",
    "sochi", "vladivostok", "norilsk", "cherepovets", "irkutsk"
]


async def _fetch_city_ranking_item(key: str, city_cfg: Any) -> Optional[CityRankingItem]:
    # Check in-memory cache first
    now = time.time()
    if key in _CITY_SNAPSHOTS_CACHE:
        cached_ts, cached_item = _CITY_SNAPSHOTS_CACHE[key]
        if now - cached_ts < SNAPSHOT_CACHE_TTL_SECONDS:
            return cached_item

    try:
        data = await asyncio.wait_for(
            query_current_air_quality(lat=city_cfg.lat, lon=city_cfg.lon),
            timeout=4.0,
        )
        if not is_verified_air_quality(data):
            return None
        # Use the same regulatory index scale, not whichever concentration field is present.
        calculator = AQICalculator()
        labels = {"pm2_5": "PM2.5", "pm10": "PM10", "no2": "NO2", "so2": "SO2", "o3": "O3"}
        scores = {labels[name]: calculator.calculate_aqi({name: value})[0]
                  for name, value in data.pollutants.model_dump().items()
                  if name in labels and finite_number(value) and value >= 0}
        top_score = max(scores.values(), default=0)
        leaders = [label for label, score in scores.items() if score == top_score and score > 0]
        dominant = leaders[0] if len(leaders) == 1 else None

        item = CityRankingItem(
            key=key,
            name=city_cfg.name,
            region=city_cfg.region,
            lat=city_cfg.lat,
            lon=city_cfg.lon,
            aqi=data.aqi.value,
            aqi_category=data.aqi.category,
            aqi_color=data.aqi.color,
            nmu_level=getattr(data, "nmu_risk", None) or "none",
            dominant_pollutant=dominant,
            pm2_5=data.pollutants.pm2_5 if data.pollutants else None,
        )
        _store_snapshot(key, item, data.timestamp)
        return item
    except Exception as exc:
        logger.debug("Ranking fetch skipped for %s: %s", key, exc)
        return None


def _fresh_items(cities: dict) -> list[CityRankingItem]:
    now = time.time()
    return [item for key, (ts, item) in _CITY_SNAPSHOTS_CACHE.items()
            if key in cities and now - ts < SNAPSHOT_CACHE_TTL_SECONDS]


async def _warm_ranking(cities: dict) -> None:
    now = time.time()
    priority_keys = ["moscow", "spb", "kazan", "ekaterinburg", "chelyabinsk", "sochi"]
    uncached = [k for k in priority_keys if k in cities and
                (k not in _CITY_SNAPSHOTS_CACHE or
                 now - _CITY_SNAPSHOTS_CACHE[k][0] >= SNAPSHOT_CACHE_TTL_SECONDS)]
    if uncached:
        await asyncio.gather(*[_fetch_city_ranking_item(k, cities[k]) for k in uncached])


async def query_national_ranking() -> NationalOverviewResponse:
    """Generate national overview ranking based on real measurements only."""
    global _RANKING_WARMUP_TASK
    cities = load_cities_config().cities
    items = _fresh_items(cities)

    # Concurrent requests share a bounded warm-up in the serving process.
    if len(items) < 4:
        loop = asyncio.get_running_loop()
        if (_RANKING_WARMUP_TASK is None or _RANKING_WARMUP_TASK.done()
                or _RANKING_WARMUP_TASK.get_loop() is not loop):
            _RANKING_WARMUP_TASK = loop.create_task(_warm_ranking(cities))
        await asyncio.shield(_RANKING_WARMUP_TASK)
        items = _fresh_items(cities)

    if not items:
        return NationalOverviewResponse(
            timestamp=datetime.now(timezone.utc).isoformat(),
            cities_count=0,
            average_aqi=None,
            summary="Рейтинг формируется по мере поступления замеров. Выберите интересующий город для анализа.",
        )

    # Sort all by AQI ascending (cleanest first)
    items.sort(key=lambda x: x.aqi)

    cleanest = items[:5]
    # Attention cities: highest AQI or having non-none NMU risk
    attention_candidates = sorted(
        items,
        key=lambda x: (x.nmu_level == "critical", x.nmu_level in ("high", "medium"), x.aqi),
        reverse=True,
    )
    attention = attention_candidates[:5]

    avg_aqi = round(sum(i.aqi for i in items) / len(items), 1)

    if avg_aqi <= 50:
        summary = f"В наблюдаемых городах РФ обстановка благоприятная (средний AQI: {avg_aqi})."
    elif avg_aqi <= 100:
        summary = f"Умеренный уровень загрязнения в наблюдаемых городах (средний AQI: {avg_aqi})."
    else:
        summary = f"Повышенный уровень загрязнения воздуха в ряде наблюдаемых городов (средний AQI: {avg_aqi})."

    return NationalOverviewResponse(
        timestamp=datetime.now(timezone.utc).isoformat(),
        cities_count=len(items),
        average_aqi=avg_aqi,
        cleanest_cities=cleanest,
        attention_cities=attention,
        all_rankings=items,
        summary=summary,
    )
