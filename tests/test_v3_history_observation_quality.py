"""Regression: current raw telemetry without a verified sample time cannot become history."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from application.services.history_storage import HistoryPersistenceService, RepositoryBackedHistoricalSnapshotStore
from history_ingestion import HistoryIngestionPipeline, InMemoryHistoricalSnapshotStore
from infrastructure.db.base import Base
from infrastructure.db.models import AirQualitySnapshotModel
from infrastructure.db.session import async_session_factory, create_async_engine_from_url
from infrastructure.repositories.sqlalchemy_history import SQLAlchemyHistoryRepository, SQLAlchemyLocationRepository
from schemas import DataSource, HistoryFreshness
from unified_weather_service import UnifiedWeatherService


@pytest.fixture
async def history_runtime(tmp_path):
    engine = create_async_engine_from_url(f"sqlite+aiosqlite:///{tmp_path / 'history.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_session_factory(engine)
    repository = SQLAlchemyHistoryRepository(sessions)
    persistence = HistoryPersistenceService(
        location_repository=SQLAlchemyLocationRepository(sessions),
        history_repository=repository,
    )
    try:
        yield repository, persistence, sessions
    finally:
        await engine.dispose()


@pytest.fixture
async def synthetic_service(monkeypatch):
    service = UnifiedWeatherService()
    # Exercise the actual combined-data callback and provider parser with
    # synthetic input; no external provider or weather calls.
    monkeypatch.setattr(service.cache_manager, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(service.cache_manager, "set", AsyncMock())
    monkeypatch.setattr(service, "_get_weather_info_safe", AsyncMock(return_value=None))
    monkeypatch.setattr(service.air_quality_service, "_get_weather_data", AsyncMock(return_value=None))
    try:
        yield service
    finally:
        await service.air_quality_service.client.aclose()


def install_provider_payload(monkeypatch, service, *, observed_at=None, pollutants=True):
    current = {"pm2_5": 8.0, "pm10": 15.0} if pollutants else {"pm2_5": None}
    if observed_at is not None:
        current["time"] = observed_at
    payload = {"latitude": 55.7558, "longitude": 37.6176, "current": current}

    async def get_current(lat, lon):
        return await service.air_quality_service._process_current_data(payload, lat, lon)

    monkeypatch.setattr(service.air_quality_service, "get_current_air_quality", get_current)


@pytest.mark.parametrize("time_case", ["missing", "malformed", "future"])
async def test_unverified_provider_time_remains_raw_but_is_never_persisted(
    monkeypatch, caplog, history_runtime, synthetic_service, time_case
):
    repository, persistence, _ = history_runtime
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    observed = {"missing": None, "malformed": "invalid-time", "future": future}[time_case]
    install_provider_payload(monkeypatch, synthetic_service, observed_at=observed)
    writes = []

    async def persist(lat, lon, data):
        writes.append(await persistence.persist_current_observation(lat=lat, lon=lon, data=data))

    synthetic_service.set_current_persistence_callback(persist)
    data = await synthetic_service.get_current_combined_data(55.7558, 37.6176)
    assert data.pollutants.pm2_5 == 8.0
    assert data.pollutants.pm10 == 15.0
    assert data.metadata.freshness == "unknown"
    assert data.metadata.confidence < 0.5
    assert writes == [False]
    assert await repository.count_snapshots() == 0
    assert "Historical observation skipped" in caplog.text
    assert "Current data persistence callback failed" not in caplog.text

    # Both scheduled storage backends must skip the sample rather than
    # reinterpret its reception time as a fresh observation.
    memory = InMemoryHistoricalSnapshotStore()
    db_store = RepositoryBackedHistoricalSnapshotStore(
        history_repository=repository, persistence_service=persistence
    )
    for store, storage in ((memory, None), (db_store, persistence)):
        fetch = AsyncMock(return_value=data)
        pipeline = HistoryIngestionPipeline(
            fetch_current_data=fetch, snapshot_store=store,
            persistence_service=storage,
            canonical_locations=[{"city_code": "moscow", "lat": 55.7558, "lon": 37.6176}],
            max_retries=2, retry_delay_seconds=0,
        )
        assert await pipeline.ingest_once() == {"total": 1, "success": 0, "failed": 1}
        assert fetch.await_count == 1
    assert memory.count() == 0
    assert await repository.count_snapshots() == 0


async def test_missing_time_and_no_pollutants_is_not_stale_history(
    monkeypatch, history_runtime, synthetic_service
):
    repository, persistence, _ = history_runtime
    install_provider_payload(monkeypatch, synthetic_service, pollutants=False)
    data = await synthetic_service.get_current_combined_data(55.7558, 37.6176)
    assert data.metadata.data_source == "fallback"
    assert data.metadata.freshness == "unknown"
    assert data.pollutants.pm2_5 is None
    assert not await persistence.persist_current_observation(lat=55.7558, lon=37.6176, data=data)
    assert await repository.count_snapshots() == 0


@pytest.mark.parametrize("age,expected", [(5, HistoryFreshness.FRESH), (45, HistoryFreshness.STALE)])
async def test_known_provider_time_persists_without_upgrading_provenance(
    monkeypatch, history_runtime, synthetic_service, age, expected
):
    repository, persistence, sessions = history_runtime
    observed = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=age)
    install_provider_payload(monkeypatch, synthetic_service, observed_at=observed.isoformat())
    data = await synthetic_service.get_current_combined_data(55.7558, 37.6176)
    assert data.timestamp == observed
    assert data.metadata.freshness == expected.value
    assert await persistence.persist_current_observation(lat=55.7558, lon=37.6176, data=data)
    assert not await persistence.persist_current_observation(lat=55.7558, lon=37.6176, data=data)
    assert await repository.count_snapshots() == 1
    async with sessions() as session:
        record = (await session.execute(select(AirQualitySnapshotModel))).scalar_one()
        assert record.source_timestamp_utc.replace(tzinfo=timezone.utc) == observed
        assert record.snapshot_hour_utc.replace(tzinfo=timezone.utc) == observed.replace(
            minute=0, second=0, microsecond=0
        )
        assert record.freshness == expected.value
        assert float(record.confidence) == pytest.approx(data.metadata.confidence)

    # Ingestion used to rescore 45-minute-old readings as fresh (its history
    # age threshold is one hour). Preserve the more conservative provider state.
    store = InMemoryHistoricalSnapshotStore()
    pipeline = HistoryIngestionPipeline(
        fetch_current_data=AsyncMock(return_value=data),
        snapshot_store=store, max_retries=0,
    )
    assert await pipeline.ingest_location(55.7558, 37.6176, "moscow")
    results = await store.query_snapshots(
        start_utc=observed-timedelta(hours=2), end_utc=observed+timedelta(hours=1)
    )
    item = results["items"][0]
    assert item.freshness == expected
    assert item.data_source == DataSource.LIVE
    assert item.metadata.freshness == expected.value
    assert item.confidence <= data.metadata.confidence
    assert item.pollutants.pm2_5 == 8.0


async def test_reject_future_time_even_when_metadata_claims_fresh(
    monkeypatch, history_runtime, synthetic_service
):
    repository, persistence, _ = history_runtime
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    install_provider_payload(monkeypatch, synthetic_service, observed_at=future)
    data = await synthetic_service.get_current_combined_data(55.7558, 37.6176)
    incorrectly_labeled = data.model_copy(update={
        "metadata": data.metadata.model_copy(update={"freshness": "fresh"})
    })
    assert not await persistence.persist_current_observation(
        lat=55.7558, lon=37.6176, data=incorrectly_labeled
    )
    assert await repository.count_snapshots() == 0
