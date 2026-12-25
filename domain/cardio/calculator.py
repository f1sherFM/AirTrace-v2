"""Domain calculations for cardio, running, and outdoor activity suitability in AirTrace v3.4."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    ActivityLevel,
    CardioAnalysisReport,
    CardioHourScore,
    CardioRecommendation,
    PrecipitationType,
    SurfaceCondition,
    ThermalZone,
)


# Open-Meteo's documented WMO interpretation code table:
# https://open-meteo.com/en/docs (includes 97 for heavy thunderstorm).
OPEN_METEO_WEATHER_CODES = frozenset({
    0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67,
    71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 97, 99,
})
THUNDERSTORM_CODES = frozenset({95, 96, 97, 99})
CAUTION_WEATHER_CODES = frozenset({45, 48, 55, 65, 75, 82, 86})


def _validate_weather_code(weather_code: int) -> None:
    if isinstance(weather_code, bool) or weather_code not in OPEN_METEO_WEATHER_CODES:
        raise ValueError("Unsupported Open-Meteo weather code")


def determine_thermal_zone(temp: float) -> ThermalZone:
    """Classify ambient temperature into a thermal zone with Siberian calibration."""
    if temp <= -24.0:
        return ThermalZone.EXTREME_FREEZE
    if temp <= -15.0:
        return ThermalZone.DEEP_FREEZE
    if temp <= -1.0:
        return ThermalZone.MILD_WINTER
    if temp < 5.0:
        return ThermalZone.MILD_CHILL
    if temp < 15.0:
        return ThermalZone.COOL_OPTIMAL
    if temp < 24.0:
        return ThermalZone.WARM
    return ThermalZone.HEAT


def _thermal_risk_temperature(temp: float, apparent_temp: float) -> float:
    """Use apparent temperature when it indicates a more adverse thermal zone."""
    if min(temp, apparent_temp) <= -15.0:
        return min(temp, apparent_temp)
    if max(temp, apparent_temp) >= 24.0:
        return max(temp, apparent_temp)
    return min(temp, apparent_temp)


def determine_surface_condition(
    weather_code: int,
    temp: float,
    precip_mm: float,
) -> Tuple[SurfaceCondition, PrecipitationType, str]:
    """
    Determine running surface condition and precipitation type from WMO code and telemetry.
    Returns: (SurfaceCondition, PrecipitationType, human_label)
    """
    _validate_weather_code(weather_code)

    # Thunderstorm takes precedence over temperature/precipitation heuristics.
    if weather_code in THUNDERSTORM_CODES:
        return SurfaceCondition.WET, PrecipitationType.THUNDERSTORM, "Гроза (покрытие требует проверки)"

    # Freezing rain / Glaze (WMO codes 56, 57, 66, 67)
    if weather_code in (56, 57, 66, 67):
        return SurfaceCondition.ICE, PrecipitationType.FREEZING_RAIN, "Гололедица / ледяной дождь (требует проверки)"

    # Snow codes (71, 73, 75, 77, 85, 86)
    if weather_code in (71, 73, 75, 77, 85, 86) or (precip_mm > 0 and temp <= -1.0):
        if weather_code in (75, 86) or precip_mm >= 3.0:
            return SurfaceCondition.COMPACT_SNOW, PrecipitationType.BLIZZARD, "Снегопад / метель (требует проверки)"
        if -2.0 <= temp <= 1.5:
            return SurfaceCondition.SLUSH, PrecipitationType.SNOW, "Снежная слякоть / каша (требует проверки)"
        return SurfaceCondition.COMPACT_SNOW, PrecipitationType.SNOW, "Укатанный снег / зимнее покрытие (требует проверки)"

    # Rain codes (61, 63, 65, 80, 81, 82)
    if weather_code in (65, 82) or precip_mm >= 5.0:
        return SurfaceCondition.WET, PrecipitationType.HEAVY_RAIN, "Сильный ливень / глубокие лужи (требует проверки)"
    if weather_code in (61, 63, 80, 81) or precip_mm >= 1.5:
        return SurfaceCondition.WET, PrecipitationType.RAIN, "Умеренный дождь / мокрое покрытие (требует проверки)"
    if weather_code in (51, 53, 55) or (0.1 <= precip_mm < 1.5):
        return SurfaceCondition.DAMP, PrecipitationType.DRIZZLE, "Мелкая морось / влажное покрытие (требует проверки)"

    if weather_code in (45, 48):
        return SurfaceCondition.DAMP, PrecipitationType.NONE, "Туман (ограниченная видимость; покрытие требует проверки)"

    # Conditions without active precipitation:
    # In Russian/Siberian reality, if temp <= 0°C, claiming "сухой чистый асфальт" is impossible:
    # overnight snow, packed snowdrifts, residual ice or winter grime are prevalent.
    if temp <= 0.0:
        return SurfaceCondition.COMPACT_SNOW, PrecipitationType.NONE, "Осадков нет (вероятен снег / накат — требует проверки)"

    if 0.0 < temp <= 3.0:
        return SurfaceCondition.DAMP, PrecipitationType.NONE, "Осадков нет (сырость / возможна наледь — требует проверки)"

    return SurfaceCondition.DRY, PrecipitationType.NONE, "Без активных осадков (преимущественно сухой асфальт)"


def calculate_run_score(
    *,
    aqi: int,
    temp: float,
    apparent_temp: float,
    precip_mm: float,
    wind_kmh: float,
    weather_code: int,
    nmu_active: bool = False,
    pm25: Optional[float] = None,
) -> Tuple[int, int, int, str]:
    """
    Calculate composite RunScore (0..100) and sub-scores.
    Formula: 40% Air + 30% Thermal + 20% Surface + 10% Wind
    Returns: (overall_score, air_score, weather_score, score_label)
    """
    if (
        not all(math.isfinite(x) for x in (aqi, temp, apparent_temp, precip_mm, wind_kmh, weather_code))
        or not 0 <= aqi <= 500
        or precip_mm < 0
        or wind_kmh < 0
        or (pm25 is not None and (not math.isfinite(pm25) or pm25 < 0))
    ):
        raise ValueError("Invalid cardio telemetry")

    # 1. Air Quality Score (0..100)
    if aqi <= 25:
        air_score = 100
    elif aqi <= 50:
        air_score = 90
    elif aqi <= 75:
        air_score = 75
    elif aqi <= 100:
        air_score = 55
    elif aqi <= 150:
        air_score = 30
    else:
        air_score = 10

    if pm25 is not None and pm25 > 35.0:
        air_score = min(air_score, 40)
    if nmu_active:
        air_score = min(air_score, 30)

    # 2. Thermal Comfort Score (0..100) with Siberian calibration
    risk_temp = _thermal_risk_temperature(temp, apparent_temp)
    thermal_zone = determine_thermal_zone(risk_temp)
    if thermal_zone == ThermalZone.COOL_OPTIMAL:
        thermal_score = 100
    elif thermal_zone == ThermalZone.WARM:
        thermal_score = 92
    elif thermal_zone == ThermalZone.MILD_CHILL:
        thermal_score = 88
    elif thermal_zone == ThermalZone.MILD_WINTER:
        # -1°C .. -14°C: Standard energetic Russian winter running
        thermal_score = 82
    elif thermal_zone == ThermalZone.DEEP_FREEZE:
        # -15°C .. -23°C: Tolerable solid Siberian freeze; runnable with buff
        thermal_score = 65
    elif thermal_zone == ThermalZone.HEAT:
        # > 24°C: Thermal stress
        penalty = min(60, int((risk_temp - 24.0) * 5))
        thermal_score = max(20, 65 - penalty)
    else:
        # EXTREME_FREEZE (<= -24°C): Dangerous for unconditioned bronchial tract
        penalty = min(70, int((abs(risk_temp) - 24.0) * 6))
        thermal_score = max(10, 35 - penalty)

    # 3. Precipitation / Surface Score (0..100)
    surface, _, _ = determine_surface_condition(weather_code, temp, precip_mm)
    if surface == SurfaceCondition.DRY:
        precip_score = 100
    elif surface == SurfaceCondition.COMPACT_SNOW:
        precip_score = 80
    elif surface == SurfaceCondition.DAMP:
        precip_score = 80
    elif surface == SurfaceCondition.SLUSH:
        precip_score = 45
    elif surface == SurfaceCondition.WET:
        precip_score = 35
    else:  # ICE
        # Critical safety stop-factor!
        precip_score = 0

    # 4. Wind Score (0..100)
    if wind_kmh <= 15.0:
        wind_score = 100
    elif wind_kmh <= 25.0:
        wind_score = 80
    elif wind_kmh <= 35.0:
        wind_score = 55
    else:
        wind_score = 25

    # Inversion stagnation penalty: near zero wind + elevated AQI
    if wind_kmh < 4.0 and aqi >= 80:
        wind_score = max(10, wind_score - 25)

    # Composite RunScore calculation
    # Notice: if surface is ICE, total score is severely capped because slipping is dangerous
    weather_score = round(0.55 * thermal_score + 0.35 * precip_score + 0.10 * wind_score)
    raw_total = (0.40 * air_score) + (0.30 * thermal_score) + (0.20 * precip_score) + (0.10 * wind_score)
    overall_score = round(raw_total)

    if surface == SurfaceCondition.ICE:
        overall_score = min(overall_score, 25)
    if thermal_zone == ThermalZone.EXTREME_FREEZE:
        overall_score = min(overall_score, 35)
    if weather_code in THUNDERSTORM_CODES:
        weather_score = min(weather_score, 35)
    elif weather_code in CAUTION_WEATHER_CODES:
        weather_score = min(weather_score, 59)
    if nmu_active or aqi > 150 or weather_code in THUNDERSTORM_CODES:
        overall_score = min(overall_score, 35)
    elif (
        aqi > 100 or air_score <= 40 or wind_kmh > 35
        or thermal_zone == ThermalZone.HEAT or weather_code in CAUTION_WEATHER_CODES
    ):
        overall_score = min(overall_score, 59)
    elif aqi > 75:
        overall_score = min(overall_score, 69)

    overall_score = max(0, min(100, overall_score))

    if overall_score >= 80:
        score_label = "Идеально"
    elif overall_score >= 60:
        score_label = "Хорошо"
    elif overall_score >= 40:
        score_label = "Умеренно"
    else:
        score_label = "Не рекомендуется"

    return overall_score, air_score, weather_score, score_label


def generate_activity_recommendations(
    *,
    overall_score: int,
    air_score: int,
    thermal_zone: ThermalZone,
    surface: SurfaceCondition,
    temp: float,
    apparent_temp: float,
    aqi: int,
    nmu_active: bool,
    weather_code: Optional[int] = None,
) -> Dict[str, CardioRecommendation]:
    """Generate specific advice for Walking, Jogging, and Tempo Run."""
    if weather_code is not None:
        _validate_weather_code(weather_code)
    if weather_code in THUNDERSTORM_CODES:
        return {
            activity.value: CardioRecommendation(
                activity=activity,
                status="danger",
                status_label="Не рекомендуется",
                badge_color="#ef4444",
                headline="Гроза: отложите занятие на улице",
                description="Следите за местными предупреждениями; отложите необязательную активность на открытом воздухе.",
                max_duration_minutes=0,
            )
            for activity in ActivityLevel
        }
    recommendations: Dict[str, CardioRecommendation] = {}
    risk_temp = _thermal_risk_temperature(temp, apparent_temp)
    thermal_zone = determine_thermal_zone(risk_temp)
    severe_air = aqi > 150 or nmu_active
    air_caution = aqi > 100 or air_score <= 40

    # 1. WALKING (Спокойная ходьба / пешие прогулки)
    walk_status = "optimal"
    walk_label = "Отлично"
    walk_color = "#10b981"
    walk_gear: List[str] = []
    walk_breathing: List[str] = ["Ориентируйтесь на самочувствие"]
    walk_pulse_drift = 0

    if severe_air:
        walk_status = "danger"
        walk_label = "Не рекомендуется"
        walk_color = "#ef4444"
        walk_headline = "Неблагоприятное качество воздуха"
        walk_desc = "Отложите необязательную длительную прогулку; учитывайте местные предупреждения."
    elif surface == SurfaceCondition.ICE:
        walk_status = "caution"
        walk_label = "Осторожно (гололёд)"
        walk_color = "#f59e0b"
        walk_headline = "Внимание на покрытие: скользко"
        walk_desc = "Гололедица или ледяная корка. Ходите не торопясь, выбирайте посыпанные тротуары."
        walk_gear.append("Обувь с нескользящим резиновым протектором или ледоступами")
    elif thermal_zone == ThermalZone.EXTREME_FREEZE:
        walk_status = "caution"
        walk_label = "С осторожностью"
        walk_color = "#f97316"
        walk_headline = "Экстремальный мороз: утепляйтесь"
        walk_desc = f"Температура с учётом ощущения до {risk_temp:.0f}°C. Сократите пребывание на морозе."
        walk_gear.extend(["Тёплые варежки", "Шерстяной шарф или бафф до самых глаз", "Термоноски"])
        walk_breathing = ["Дышите только носом, не разговаривайте на ходу"]
    elif overall_score < 40:
        walk_status = "danger"
        walk_label = "Не рекомендуется"
        walk_color = "#ef4444"
        walk_headline = "Неблагоприятные условия"
        walk_desc = "Отложите необязательную длительную прогулку."
    elif air_caution or overall_score < 70 or thermal_zone == ThermalZone.HEAT:
        walk_status = "caution"
        walk_label = "С осторожностью"
        walk_color = "#f59e0b"
        walk_headline = "Условия для прогулки ограничены"
        walk_desc = "Учитывайте загрязнение, погоду и состояние дорожного покрытия; сократите нагрузку."
        if air_caution:
            walk_gear.append("Учитывайте местные предупреждения о загрязнении воздуха")
    else:
        walk_headline = "Отличные условия для прогулки"
        walk_desc = "Прекрасное время для пешей прогулки на свежем воздухе для здоровья и иммунитета."
        if thermal_zone in (ThermalZone.MILD_WINTER, ThermalZone.DEEP_FREEZE):
            walk_gear.extend(["Зимняя теплая обувь", "Шапка и перчатки"])

    recommendations["walking"] = CardioRecommendation(
        activity=ActivityLevel.WALKING,
        status=walk_status,
        status_label=walk_label,
        badge_color=walk_color,
        headline=walk_headline,
        description=walk_desc,
        max_duration_minutes=90 if walk_status == "optimal" else (0 if walk_status == "danger" else None),
        gear_tips=walk_gear,
        breathing_tips=walk_breathing,
        pulse_drift_bpm=walk_pulse_drift,
    )

    # 2. JOGGING (Оздоровительный бег / джоггинг)
    jog_gear: List[str] = []
    jog_breathing: List[str] = ["Равномерное носовое или смешанное дыхание"]
    jog_pulse_drift = 0

    if severe_air:
        jog_status = "danger"
        jog_label = "Не рекомендуется"
        jog_color = "#ef4444"
        jog_headline = "Неблагоприятное качество воздуха"
        jog_desc = "Отложите уличную пробежку."
        jog_max_dur = 0
    elif surface == SurfaceCondition.ICE:
        jog_status = "danger"
        jog_label = "Не рекомендуется"
        jog_color = "#ef4444"
        jog_headline = "Опасность травм из-за гололедицы"
        jog_desc = "Высокий риск падения и вывиха голеностопа. Замените уличную пробежку беговой дорожкой или манежем."
        jog_max_dur = 0
    elif thermal_zone == ThermalZone.EXTREME_FREEZE:
        jog_status = "danger"
        jog_label = "Экстремальный мороз"
        jog_color = "#ef4444"
        jog_headline = f"Мороз (до {risk_temp:.0f}°C с учётом ощущения)"
        jog_desc = "Холод и интенсивное дыхание могут увеличивать нагрузку. Перенесите тренировку в тепло."
        jog_max_dur = 0
    elif overall_score < 40:
        jog_status = "danger"
        jog_label = "Не рекомендуется"
        jog_color = "#ef4444"
        jog_headline = "Неблагоприятные условия"
        jog_desc = "Перенесите пробежку в помещение."
        jog_max_dur = 0
    elif air_caution or (overall_score < 60 and thermal_zone != ThermalZone.HEAT):
        jog_status = "caution"
        jog_label = "Ограничить"
        jog_color = "#f97316"
        jog_headline = "Неблагоприятные условия"
        jog_desc = "Снизьте нагрузку или перенесите занятие в помещение; оцените актуальные предупреждения."
        jog_max_dur = None
        jog_pulse_drift = 6
    elif thermal_zone == ThermalZone.DEEP_FREEZE:
        jog_status = "good"
        jog_label = "Крепкий мороз"
        jog_color = "#38bdf8"
        jog_headline = f"Крепкий мороз (до {risk_temp:.0f}°C с учётом ощущения)"
        jog_desc = "Даже привыкшим к сибирской зиме стоит учитывать индивидуальную переносимость холода; защитите лицо баффом."
        jog_max_dur = 45
        jog_gear.extend(["Бафф / термомаска на шею и лицо", "Варежки вместо перчаток", "Ветрозащитные тайтсы с начесом"])
        jog_breathing = ["Вдох через бафф для согревания входящего потока"]
    elif thermal_zone == ThermalZone.HEAT:
        jog_status = "caution"
        jog_label = "Жара"
        jog_color = "#f59e0b"
        jog_headline = f"Жарко ({temp:.0f}°C): риск перегрева"
        jog_desc = "Бегите в тенистом парке, пейте воду каждые 15 минут, контролируйте пульс."
        jog_max_dur = 40
        jog_pulse_drift = 8
        jog_gear.extend(["Кепка от солнца", "Бутылка с изотоником"])
    else:
        jog_status = "optimal"
        jog_label = "Отлично"
        jog_color = "#10b981"
        jog_headline = "Идеальное время для лёгкой пробежки"
        jog_desc = "Благоприятный баланс чистоты воздуха и температуры. Организм получит максимум пользы."
        jog_max_dur = 60
        if thermal_zone == ThermalZone.MILD_WINTER:
            jog_gear.extend(["Тонкое термобелье", "Кроссовки с цепкой подошвой", "Легкая шапка"])

    recommendations["jogging"] = CardioRecommendation(
        activity=ActivityLevel.JOGGING,
        status=jog_status,
        status_label=jog_label,
        badge_color=jog_color,
        headline=jog_headline,
        description=jog_desc,
        max_duration_minutes=jog_max_dur,
        gear_tips=jog_gear,
        breathing_tips=jog_breathing,
        pulse_drift_bpm=jog_pulse_drift,
    )

    # 3. TEMPO RUN (Интенсивный бег / темповые интервалы / VO2 Max)
    tempo_gear: List[str] = []
    tempo_breathing: List[str] = ["Предельная легочная вентиляция (до 100+ л/мин)"]
    tempo_pulse_drift = 0

    if surface in (SurfaceCondition.ICE, SurfaceCondition.SLUSH, SurfaceCondition.WET):
        tempo_status = "danger"
        tempo_label = "Не рекомендуется"
        tempo_color = "#ef4444"
        tempo_headline = "Трасса не подходит для скоростных работ"
        tempo_desc = "Скользкое или мокрое покрытие не даёт толчка стопы и провоцирует травму мышц задней поверхности бедра."
        tempo_max_dur = 0
    elif thermal_zone in (ThermalZone.EXTREME_FREEZE, ThermalZone.DEEP_FREEZE):
        tempo_status = "danger"
        tempo_label = "Слишком холодно"
        tempo_color = "#ef4444"
        tempo_headline = f"Мороз (до {risk_temp:.0f}°C с учётом ощущения): не выполняйте интервалы"
        tempo_desc = "Интенсивное дыхание на морозе может быть неблагоприятно. Перенесите скоростную тренировку в помещение."
        tempo_max_dur = 0
    elif aqi > 75 or nmu_active or air_caution or overall_score < 40 or (overall_score < 60 and thermal_zone != ThermalZone.HEAT):
        tempo_status = "danger"
        tempo_label = "Смог (опасно)"
        tempo_color = "#ef4444"
        tempo_headline = "Высокая токсическая нагрузка"
        tempo_desc = "Погодные условия или качество воздуха неблагоприятны для интенсивного бега."
        tempo_max_dur = 0
        tempo_pulse_drift = 10
    elif thermal_zone == ThermalZone.HEAT:
        tempo_status = "caution"
        tempo_label = "Жара"
        tempo_color = "#f59e0b"
        tempo_headline = "Перегрев сердечно-сосудистой системы"
        tempo_desc = "При высокой температуре сердце бьется чаще, лактат накапливается быстрее. Снизьте целевой темп на 15–20 сек/км."
        tempo_max_dur = 35
        tempo_pulse_drift = 12
    else:
        tempo_status = "optimal"
        tempo_label = "Отлично"
        tempo_color = "#10b981"
        tempo_headline = "Отличные условия для темповой тренировки"
        tempo_desc = "Воздух чистый, сцепление надежное, температура способствует быстрому отводу тепла от работающих мышц."
        tempo_max_dur = 60

    recommendations["tempo_run"] = CardioRecommendation(
        activity=ActivityLevel.TEMPO_RUN,
        status=tempo_status,
        status_label=tempo_label,
        badge_color=tempo_color,
        headline=tempo_headline,
        description=tempo_desc,
        max_duration_minutes=tempo_max_dur,
        gear_tips=tempo_gear,
        breathing_tips=tempo_breathing,
        pulse_drift_bpm=tempo_pulse_drift,
    )

    return recommendations


def analyze_city_cardio(
    *,
    city_key: str,
    city_name: str,
    region: Optional[str],
    current_aqi: int,
    pollutants: Dict[str, Any],
    weather_data: Dict[str, Any],
    hourly_forecast: List[Dict[str, Any]],
    nmu_active: bool = False,
) -> CardioAnalysisReport:
    """Complete analytical synthesis of air quality and weather telemetry into CardioReport."""
    temp = float(weather_data["temperature"])
    apparent_temp = float(weather_data.get("apparent_temperature", temp))
    precip_mm = float(weather_data["precipitation"])
    _validate_weather_code(weather_data["weather_code"])
    weather_code = int(weather_data["weather_code"])
    wind_kmh = float(weather_data["wind_speed"])
    wind_gusts = float(weather_data.get("wind_gusts", wind_kmh * 1.3))
    pm25 = pollutants.get("pm2_5")

    thermal_zone = determine_thermal_zone(_thermal_risk_temperature(temp, apparent_temp))
    surface, _, surface_label = determine_surface_condition(weather_code, temp, precip_mm)

    overall_score, air_score, weather_score, score_label = calculate_run_score(
        aqi=current_aqi,
        temp=temp,
        apparent_temp=apparent_temp,
        precip_mm=precip_mm,
        wind_kmh=wind_kmh,
        weather_code=weather_code,
        nmu_active=nmu_active,
        pm25=pm25,
    )

    # AQI can exist with only a subset of pollutant measurements. In this
    # PM2.5-focused report, do not infer clean particulate air when it is missing.
    if pm25 is None:
        overall_score = min(overall_score, 39)
        air_score = min(air_score, 40)
        score_label = "Не рекомендуется"

    score_colors = {
        "Идеально": "#10b981",
        "Хорошо": "#2dd4bf",
        "Умеренно": "#f59e0b",
        "Не рекомендуется": "#ef4444",
    }
    score_color = score_colors.get(score_label, "#38bdf8")

    # Air quality summary
    dominant = "PM2.5" if (pm25 or 0) > 20 else ("NO2" if (pollutants.get("no2") or 0) > 30 else None)
    if pm25 is None:
        air_summary = f"Нет данных о PM2.5 (AQI {current_aqi}); условия для активности не оценены полностью."
    elif nmu_active or current_aqi > 150 or air_score <= 40:
        air_summary = f"Внимание: неблагоприятные данные о качестве воздуха (AQI {current_aqi}); учитывайте местные предупреждения."
    elif current_aqi <= 50:
        air_summary = f"Воздух в г. {city_name} чистый (AQI {current_aqi}). Индивидуальные риски для здоровья сохраняются."
    elif current_aqi <= 100:
        air_summary = f"Качество воздуха умеренное (AQI {current_aqi}). При глубоком дыхании на бегу есть легкая нагрузка на дыхательные пути."
    else:
        air_summary = f"Внимание: повышенная концентрация смога (AQI {current_aqi}). Интенсивное дыхание на улице нежелательно."

    # Weather summary
    if weather_code in THUNDERSTORM_CODES:
        weath_summary = f"Гроза: {temp:.0f}°C (ощущается как {apparent_temp:.0f}°C). Отложите занятие на улице."
    elif thermal_zone in (ThermalZone.MILD_WINTER, ThermalZone.DEEP_FREEZE):
        weath_summary = f"Зимняя погода: {temp:.0f}°C (ощущается как {apparent_temp:.0f}°C). Покрытие: {surface_label}."
    elif thermal_zone == ThermalZone.EXTREME_FREEZE:
        weath_summary = f"Суровый сибирский мороз: {temp:.0f}°C (ощущается как {apparent_temp:.0f}°C). Учитывайте риск переохлаждения."
    elif thermal_zone == ThermalZone.HEAT:
        weath_summary = f"Жаркая погода: {temp:+.0f}°C (ощущается как {apparent_temp:+.0f}°C). Учитывайте риск перегрева."
    else:
        weath_summary = f"Температура: {temp:+.0f}°C (ощущается как {apparent_temp:+.0f}°C). Покрытие: {surface_label}."

    # Verdict summary
    if overall_score >= 80:
        verdict = f"Отличный момент для кардио в г. {city_name}! Чистый воздух и рабочая погода."
    elif overall_score >= 60:
        verdict = f"Условия для тренировки в г. {city_name} хорошие. Обратите внимание на экипировку по погоде."
    elif overall_score >= 40:
        verdict = f"Пограничные условия в г. {city_name}. Снизьте интенсивность или сократите время пробежки."
    else:
        verdict = f"Сегодня в г. {city_name} тренироваться на улице не рекомендуется. Лучше провести занятие в помещении."

    # Build recommendations
    recs = generate_activity_recommendations(
        overall_score=overall_score,
        air_score=air_score,
        thermal_zone=thermal_zone,
        surface=surface,
        temp=temp,
        apparent_temp=apparent_temp,
        aqi=current_aqi,
        nmu_active=nmu_active,
        weather_code=weather_code,
    )

    # Process hourly timeline (up to 24h)
    hourly_timeline: List[CardioHourScore] = []
    best_hour_score = -1
    best_hour_label = None
    worst_hour_score = 999
    worst_hour_label = None

    for item in hourly_forecast[:24]:
        try:
            ts = str(item["timestamp"])
            instant = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                continue
            instant = instant.astimezone(timezone.utc)
            ts = instant.isoformat()
            hour_lbl = instant.strftime("%H:%M UTC")
            window_label = instant.strftime("%d.%m %H:%M UTC")
            h_aqi = int(item["aqi"])
            h_temp = float(item["temperature"])
            h_app_temp = float(item["apparent_temperature"])
            h_precip = float(item["precipitation"])
            _validate_weather_code(item["weather_code"])
            h_wcode = int(item["weather_code"])
            h_wind = float(item["wind_speed"])
            h_surface, _, _ = determine_surface_condition(h_wcode, h_temp, h_precip)
            h_pm25 = item.get("pm25")
            h_score, h_air, h_weath, _ = calculate_run_score(
                aqi=h_aqi,
                temp=h_temp,
                apparent_temp=h_app_temp,
                precip_mm=h_precip,
                wind_kmh=h_wind,
                weather_code=h_wcode,
                nmu_active=nmu_active or bool(item.get("nmu_active")),
                pm25=h_pm25,
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            # Incomplete hours can never be promoted to safe windows.
            continue

        if h_pm25 is None:
            # Partial forecast must not be interpreted as clean particulate air.
            continue
        is_green = h_score >= 70 and h_surface != SurfaceCondition.ICE
        hourly_timeline.append(
            CardioHourScore(
                timestamp=ts,
                hour_label=hour_lbl,
                run_score=h_score,
                air_score=h_air,
                weather_score=h_weath,
                aqi=h_aqi,
                temperature=h_temp,
                apparent_temperature=h_app_temp,
                precipitation=h_precip,
                weather_code=h_wcode,
                surface_condition=h_surface,
                is_green_window=is_green,
            )
        )

        if is_green and h_score > best_hour_score:
            best_hour_score = h_score
            best_hour_label = window_label
        if h_score < worst_hour_score:
            worst_hour_score = h_score
            worst_hour_label = window_label

    best_window = f"{best_hour_label} (RunScore {best_hour_score})" if best_hour_label else None
    worst_window = f"{worst_hour_label} (RunScore {worst_hour_score})" if worst_hour_label else None

    # Gear checklist
    checklist = [
        "Правило 250 м: выбирайте парковые дорожки вдали от автомагистралей",
        "Дыхание: сохраняйте носовой вдох или используйте бафф при холодном воздухе",
    ]
    if surface == SurfaceCondition.ICE:
        checklist.insert(0, "⚠️ Скользко: шипы или обувь с зимним фрикционным протектором")
    elif surface in (SurfaceCondition.SLUSH, SurfaceCondition.WET):
        checklist.insert(0, "Влагозащитные кроссовки (Gore-Tex) и плотные спортивные носки")
    if thermal_zone in (ThermalZone.MILD_WINTER, ThermalZone.DEEP_FREEZE):
        checklist.append("Одежда в 2–3 слоя: термобелье (влагоотвод), флис (тепло), ветровка")
    elif thermal_zone == ThermalZone.HEAT:
        checklist.append("Кепка со светлым козырьком и солнцезащитные очки")

    hydration = 600 if thermal_zone == ThermalZone.HEAT else (450 if thermal_zone == ThermalZone.DEEP_FREEZE else 500)
    requires_surface_check = (
        temp <= 3.0
        or precip_mm > 0.0
        or surface in (
            SurfaceCondition.ICE,
            SurfaceCondition.SLUSH,
            SurfaceCondition.COMPACT_SNOW,
            SurfaceCondition.WET,
            SurfaceCondition.DAMP,
        )
    )

    return CardioAnalysisReport(
        city_key=city_key,
        city_name=city_name,
        region=region,
        overall_score=overall_score,
        score_label=score_label,
        score_color=score_color,
        verdict_summary=verdict,
        pm25_available=pm25 is not None,
        air_quality_score=air_score,
        air_quality_summary=air_summary,
        dominant_pollutant=dominant,
        nmu_active=nmu_active,
        weather_score=weather_score,
        weather_summary=weath_summary,
        temperature=temp,
        apparent_temperature=apparent_temp,
        thermal_zone=thermal_zone,
        surface_condition=surface,
        surface_label=surface_label,
        requires_surface_check=requires_surface_check,
        precipitation_mm=precip_mm,
        wind_speed_kmh=wind_kmh,
        wind_gusts_kmh=wind_gusts,
        best_window_today=best_window,
        worst_window_today=worst_window,
        recommendations=recs,
        hourly_timeline=hourly_timeline,
        hydration_ml_per_hour=hydration,
        gear_checklist=checklist,
        safety_rules=[
            "Ориентируйтесь на пульс (ЧСС), а не на минутный темп: при загрязнении и морозе пульс выше",
            "Заканчивайте тренировку возле тёплого помещения, чтобы не остывать на ветру",
        ],
    )
