"""Tests for AirTrace v3.4 Cardio & Outdoor Running/Walking Engine."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock

from domain.cardio import (
    ActivityLevel,
    analyze_city_cardio,
    SurfaceCondition,
    ThermalZone,
    calculate_run_score,
    determine_surface_condition,
    determine_thermal_zone,
    generate_activity_recommendations,
)
from main import app

client = TestClient(app)
ADVISORY_TIME = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)


def test_thermal_zone_siberian_calibration():
    """Verify that thermal zones reflect realistic Siberian cold tolerance thresholds."""
    assert determine_thermal_zone(-30.0) == ThermalZone.EXTREME_FREEZE
    assert determine_thermal_zone(-24.5) == ThermalZone.EXTREME_FREEZE
    assert determine_thermal_zone(-24.0) == ThermalZone.EXTREME_FREEZE

    # -15°C to -23.9°C: Tolerable solid freeze (workable with face buff)
    assert determine_thermal_zone(-23.0) == ThermalZone.DEEP_FREEZE
    assert determine_thermal_zone(-21.0) == ThermalZone.DEEP_FREEZE
    assert determine_thermal_zone(-18.0) == ThermalZone.DEEP_FREEZE
    assert determine_thermal_zone(-15.0) == ThermalZone.DEEP_FREEZE

    # -1°C to -14.9°C: Standard energetic winter running
    assert determine_thermal_zone(-14.0) == ThermalZone.MILD_WINTER
    assert determine_thermal_zone(-10.0) == ThermalZone.MILD_WINTER
    assert determine_thermal_zone(-3.0) == ThermalZone.MILD_WINTER

    # Other zones
    assert determine_thermal_zone(2.0) == ThermalZone.MILD_CHILL
    assert determine_thermal_zone(10.0) == ThermalZone.COOL_OPTIMAL
    assert determine_thermal_zone(18.0) == ThermalZone.WARM
    assert determine_thermal_zone(28.0) == ThermalZone.HEAT


def test_surface_condition_detection():
    """Verify surface conditions and safety classifications from weather codes and temp."""
    # Freezing rain / Glaze code 66 -> ICE
    surface, ptype, label = determine_surface_condition(weather_code=66, temp=-2.0, precip_mm=1.0)
    assert surface == SurfaceCondition.ICE
    assert "гололедица" in label.lower()

    # Dry weather
    surface, ptype, label = determine_surface_condition(weather_code=0, temp=12.0, precip_mm=0.0)
    assert surface == SurfaceCondition.DRY
    assert "сухой" in label.lower()

    # Heavy rain
    surface, ptype, label = determine_surface_condition(weather_code=65, temp=15.0, precip_mm=6.0)
    assert surface == SurfaceCondition.WET
    assert "ливень" in label.lower()

    # Slush around zero with snow
    surface, ptype, label = determine_surface_condition(weather_code=71, temp=0.0, precip_mm=1.0)
    assert surface == SurfaceCondition.SLUSH
    assert "слякоть" in label.lower()


def test_run_score_weights_and_safety_caps():
    """Verify that RunScore calculates correctly and respects safety caps."""
    # 1. Ideal conditions: clean air, optimal cool temperature, dry, gentle breeze
    score, air_s, weath_s, label = calculate_run_score(
        aqi=20,
        temp=10.0,
        apparent_temp=10.0,
        precip_mm=0.0,
        wind_kmh=8.0,
        weather_code=0,
    )
    assert score >= 90
    assert label == "Идеально"
    assert air_s == 100

    # 2. Ice / Freezing Rain safety cap: score must be capped at <= 25 even if air is 100% clean
    score_ice, _, _, label_ice = calculate_run_score(
        aqi=15,
        temp=-2.0,
        apparent_temp=-4.0,
        precip_mm=1.0,
        wind_kmh=10.0,
        weather_code=66,  # Freezing rain
    )
    assert score_ice <= 25
    assert label_ice == "Не рекомендуется"

    # 3. Extreme frost (<= -24°C): score must be capped at <= 35
    score_frost, _, _, label_frost = calculate_run_score(
        aqi=15,
        temp=-26.0,
        apparent_temp=-31.0,
        precip_mm=0.0,
        wind_kmh=10.0,
        weather_code=0,
    )
    assert score_frost <= 35
    assert label_frost == "Не рекомендуется"

    # 4. Severe smog / NMU: score capped at <= 35 even in perfect +12°C weather
    score_smog, air_smog, _, label_smog = calculate_run_score(
        aqi=160,
        temp=12.0,
        apparent_temp=12.0,
        precip_mm=0.0,
        wind_kmh=5.0,
        weather_code=0,
        nmu_active=True,
    )
    assert score_smog <= 35
    assert air_smog <= 30
    assert label_smog == "Не рекомендуется"


def test_activity_recommendations_differentiation():
    """Verify that Walking, Jogging, and Tempo Run receive differentiated advice."""
    # Under deep freeze (-18°C) with clean air:
    # Jogging is 'good' with buff, Tempo is 'danger' (bronchial spasm), Walking is 'optimal' or 'good'
    recs = generate_activity_recommendations(
        overall_score=70,
        air_score=90,
        thermal_zone=ThermalZone.DEEP_FREEZE,
        surface=SurfaceCondition.COMPACT_SNOW,
        temp=-18.0,
        apparent_temp=-23.0,
        aqi=30,
        nmu_active=False,
    )
    assert "walking" in recs
    assert "jogging" in recs
    assert "tempo_run" in recs

    assert recs["walking"].status == "optimal"
    assert recs["jogging"].status == "good"
    assert any("бафф" in t.lower() for t in recs["jogging"].gear_tips)

    # Tempo run must be blocked during -18°C
    assert recs["tempo_run"].status == "danger"
    assert recs["tempo_run"].max_duration_minutes == 0


def test_api_v3_cardio_endpoint(monkeypatch):
    """Verify that /v3/cardio/{city} returns full cardio report with V3 headers."""
    report = _report(hourly=True)
    monkeypatch.setattr("api.v3.routes.get_city_cardio_analysis", AsyncMock(return_value=report))
    response = client.get("/v3/cardio/moscow")
    assert response.status_code == 200
    assert response.headers.get("X-AirTrace-API-Version") == "3"

    data = response.json()
    assert data["city_key"] == "moscow"
    assert data["city_name"] == "Москва"
    assert "overall_score" in data
    assert 0 <= data["overall_score"] <= 100
    assert "score_label" in data
    assert "air_quality_summary" in data
    assert "weather_summary" in data
    assert "thermal_zone" in data
    assert "surface_condition" in data
    assert "recommendations" in data
    assert "walking" in data["recommendations"]
    assert "jogging" in data["recommendations"]
    assert "tempo_run" in data["recommendations"]
    assert len(data["hourly_timeline"]) > 0
    assert len(data["gear_checklist"]) > 0


def test_api_v3_cardio_city_not_found():
    """Verify that /v3/cardio returns 404 for unknown city key."""
    response = client.get("/v3/cardio/nonexistent_unknown_city")
    assert response.status_code == 404


def _report(
    *, aqi=20, temp=10.0, apparent_temp=10.0, pm25=5.0, nmu=False,
    hourly=False, weather_code=0, precipitation=0.0,
):
    telemetry = {
        "temperature": temp, "apparent_temperature": apparent_temp,
        "precipitation": precipitation, "weather_code": weather_code, "wind_speed": 5.0,
    }
    return analyze_city_cardio(
        city_key="moscow", city_name="Москва", region="Москва",
        current_aqi=aqi, pollutants={"pm2_5": pm25}, weather_data=telemetry,
        hourly_forecast=[{"timestamp": "2026-01-01T10:00:00+00:00", "aqi": aqi, "pm25": pm25, **telemetry}] if hourly else [],
        nmu_active=nmu,
    )


@pytest.mark.parametrize("aqi,pm25,nmu", [(160, 5.0, False), (20, 50.0, False), (20, 5.0, True)])
def test_bad_air_cannot_be_ideal_despite_good_weather(aqi, pm25, nmu):
    report = _report(aqi=aqi, pm25=pm25, nmu=nmu)
    assert report.overall_score < 60
    assert report.recommendations["jogging"].status in {"caution", "danger"}
    assert report.recommendations["tempo_run"].status == "danger"
    assert report.recommendations["tempo_run"].max_duration_minutes == 0
    assert "Внимание" in report.air_quality_summary
    if aqi > 150 or nmu:
        assert report.overall_score <= 35
        assert report.recommendations["walking"].status == "danger"
        assert report.recommendations["jogging"].max_duration_minutes == 0


def test_apparent_extreme_cold_blocks_running_and_timeline():
    report = _report(temp=-12.0, apparent_temp=-30.0, hourly=True)
    assert report.overall_score <= 35
    assert report.recommendations["jogging"].status == "danger"
    assert report.recommendations["jogging"].max_duration_minutes == 0
    assert report.recommendations["tempo_run"].max_duration_minutes == 0
    assert report.best_window_today is None
    assert not report.hourly_timeline[0].is_green_window


def test_no_fabricated_forecast_windows():
    report = _report()
    assert report.best_window_today is None
    assert report.worst_window_today is None
    assert report.hourly_timeline == []


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), -1.0])
def test_invalid_precipitation_is_rejected(bad_value):
    with pytest.raises(ValueError):
        calculate_run_score(aqi=20, temp=10, apparent_temp=10, precip_mm=bad_value, wind_kmh=5, weather_code=0)


def test_activity_advisory_escalates_monotonically():
    from domain.advisory import generate_activity_advisories

    rank = {"optimal": 0, "moderate": 1, "caution": 2, "restricted": 3}
    for aqi in (20, 80, 120, 250):
        prior = None
        for nmu in ("none", "low", "medium", "high", "critical"):
            result = generate_activity_advisories(aqi_value=aqi, nmu_level=nmu, generated_at=ADVISORY_TIME)
            levels = [rank[card.status] for card in result.activities]
            assert result.aqi == aqi
            if prior is not None:
                assert all(new >= old for old, new in zip(prior, levels))
            prior = levels
        assert all(level == 3 for level in prior)
    critical = generate_activity_advisories(aqi_value=20, nmu_level="critical", generated_at=ADVISORY_TIME)
    assert "НМУ" in critical.summary or "метеоусловий" in critical.summary


def test_untrusted_aqi_does_not_produce_green_advisory():
    from domain.advisory import generate_activity_advisories

    result = generate_activity_advisories(aqi_value=0, data_available=False, generated_at=ADVISORY_TIME)
    assert not result.data_available
    assert all(card.status == "unavailable" for card in result.activities)


def test_missing_pm25_never_produces_green_cardio():
    report = _report(pm25=None, hourly=True)
    assert not report.pm25_available
    assert report.overall_score < 40
    assert report.best_window_today is None
    assert report.recommendations["jogging"].status == "danger"
    assert "Нет данных о PM2.5" in report.air_quality_summary


@pytest.mark.parametrize("code", [95, 96, 97, 99])
@pytest.mark.parametrize("temp", [-28.0, 10.0])
def test_thunderstorms_block_all_activities_even_without_precipitation(code, temp):
    report = _report(temp=temp, apparent_temp=temp, weather_code=code, hourly=True)
    assert report.overall_score <= 35
    assert report.weather_score <= 35
    assert "Гроза" in report.surface_label
    assert "Гроза" in report.weather_summary
    assert all(r.status == "danger" and r.max_duration_minutes == 0 for r in report.recommendations.values())
    assert report.best_window_today is None
    assert not report.hourly_timeline[0].is_green_window


@pytest.mark.parametrize("code", [45, 48, 55, 65, 75, 82, 86])
def test_heavy_weather_and_fog_are_not_green_windows(code):
    report = _report(weather_code=code, hourly=True, precipitation=6.0)
    assert report.overall_score < 70
    assert report.best_window_today is None
    assert not report.hourly_timeline[0].is_green_window


@pytest.mark.parametrize("code", [4, 94, 97.5, 100, -1, True])
def test_undocumented_weather_codes_fail_closed(code):
    with pytest.raises(ValueError, match="Unsupported"):
        determine_surface_condition(code, 10.0, 0.0)
    with pytest.raises(ValueError, match="Unsupported"):
        _report(weather_code=code)


def test_advisory_uses_explicit_time_without_clock_dependency():
    from domain.advisory import generate_activity_advisories

    aware_time = ADVISORY_TIME.astimezone(timezone(timedelta(hours=5)))
    for available in (True, False):
        kwargs = dict(aqi_value=20, data_available=available, generated_at=aware_time)
        result = generate_activity_advisories(**kwargs)
        assert result.generated_at == ADVISORY_TIME.isoformat()
        assert result == generate_activity_advisories(**kwargs)
    with pytest.raises(ValueError, match="timezone aware"):
        generate_activity_advisories(aqi_value=20, generated_at=ADVISORY_TIME.replace(tzinfo=None))
