# AirTrace v3 Release & Architecture Specification

## Overview

AirTrace v3 is a major evolutionary milestone for the platform, turning a raw data and alert monitoring tool into a comprehensive, citizen-friendly air quality intelligence ecosystem for Russian cities.

While AirTrace v2 established a robust modular monolith and persistence foundation, v3 focuses on:
1. **User Experience & Visual Analytics**: Interactive SVG timelines, intuitive AQI danger zones, and actionable advice.
2. **City Coverage & Discovery**: Expansion from 9 hardcoded cities to 75+ major Russian industrial, regional, and population centers, with instant fuzzy search and Latin/Cyrillic transliteration.
3. **Domain Lifestyle & Health Advisory Engine**: Direct translation of raw PM2.5/AQI numbers and NMU alerts into 5 tangible daily guidelines (outdoor sports, window ventilation, masks/respirators, HEPA air purifiers, and sensitive group precautions).
4. **National Comparative Analytics**: National air quality leaderboard and rankings (cleanest cities vs pollution watch zones).
5. **Modern API v3 Contract**: Ergonomic endpoints with city-name resolution (`GET /v3/current?city=kazan`), pre-calculated forecast peaks, and backward compatibility with v1 and v2.

---

## What AirTrace v3 Delivers

### 1. Domain Lifestyle & Health Advisory Engine (`domain/advisory/`)
Raw AQI numbers (e.g. `AQI 85`) often lack meaning for everyday users. AirTrace v3 applies deterministic environmental heuristics to provide non-clinical, informational guidance:
- **Спорт на улице (Outdoor Sports)**: Advice on running, cycling, and workouts. Recommends moving indoors or adjusting intensity when PM2.5 and AQI rise.
- **Проветривание (Ventilation)**: Provides outdoor-smog context for ventilation decisions without guaranteeing indoor conditions.
- **Защитная маска (Mask Protection)**: Provides general particulate protection reminders, not mandatory individual prescriptions.
- **Очиститель воздуха (Air Purifier)**: Advises on HEPA filter intensity, indoor microclimate, and humidity.
- **Чувствительные группы (Sensitive Groups)**: General precautions for sensitive groups; individual decisions belong with the relevant professional.

### 2. Expanded Russian City Catalog & Smart Discovery (`application/queries/cities.py`)
- Centralized catalog in `config/cities.yaml` expanded to 75+ cities across all federal districts (Central, North-West, Volga, Ural, Siberia, Far East, South, North Caucasus).
- Instant fuzzy search supporting Russian names, English transliteration (e.g. `krasnoyarsk` -> `Красноярск`), and administrative regions (e.g. `Татарстан` -> `Казань`).
- Direct coordinate resolution: users can query `/v3/current?city=sochi` without knowing exact latitude and longitude.

### 3. National Air Quality Ranking (`application/queries/ranking.py`)
- Computes average AQI over cities with verified observations, not a representative national average; the average is null when no measurements are available.
- Highlights Top Cleanest Cities and Attention Needed / NMU Alert Zones.
- Exposed via public endpoint `GET /v3/cities/ranking` and rendered directly on the homepage.

### 4. Visual Interactive Charts (`web/static/js/airtrace_v3.js`)
- Replaces raw text card lists with a pure SVG interactive timeline chart:
  - Color-coded safety zones (Green 0-50, Yellow 51-100, Orange 101-150, Red >150).
  - Hover tooltips displaying exact time, AQI, category, and PM2.5 concentrations.
  - The SVG chart logic uses vanilla JavaScript; the broader interface may require network resources.

### 5. LocalStorage Favorites System
- Users can star any city with the ⭐️ button.
- Saved favorites appear as quick-access chips in the global header for one-click switching.

### 6. Public API v3 (`api/v3/`)
- `GET /v3/cities`: Search and list cities with region metadata.
- `GET /v3/cities/ranking`: National comparative overview.
- `GET /v3/activities/advice`: Structured activity and health recommendations.
- `GET /v3/current`: Current air quality with advisory and city details (supports `?city=...` and `?lat=...&lon=...`).
- `GET /v3/forecast`: Verified forecast with automated peak analysis (`summary.peak_aqi`, `summary.safest_hour`, `summary.trend`). The historical field `safest_hour` may be null and denotes a comparatively lower-risk candidate, not a safety guarantee.
- `GET /v3/history`: Historical data queries.
- `GET /v3/trends`: Daily aggregated trends.
- `GET /v3/health`: System and dependency health probes.
- `GET /v3/cardio/{city}`: Informational RunScore and available forecast periods, based on verified air quality and matching weather timestamps.
- `POST /v3/ai/consult`: General questions about air quality/weather; free-text fields are capped at 1,000 characters. `GET /v3/ai/consult` only provides generic advice (free text in URLs is rejected).

---

## Backward Compatibility & Verification

- All `v1` legacy routes (`/weather/current`, `/weather/forecast`, `/history`) remain intact.
- The existing v2 public routes (`/v2/current`, `/v2/forecast`, `/v2/history`, `/v2/trends`, `/v2/alerts`) remain available.
- Focused legacy API/OpenAPI and SSR tests, new v3 regressions, confidence properties, and client/service-worker checks are included in CI. Tests use synthetic telemetry and blocked network sockets; they do not prove complete compatibility or validate live data, medical recommendations, or production deployment.


## Data quality, safety and AI privacy

- AirTrace is an environmental information service, not medical or veterinary advice. RunScore and AQI/risk categories are heuristics, not personalized clinical assessments; no score or forecast window guarantees safety. Respect local advisories and individual professional guidance.
- Positive activity guidance requires verified current observations. Stale, synthetic, invalid, or unavailable inputs cannot produce favorable advice; cardio and forecast routes report data unavailability when required telemetry is absent. Only matching actual forecast timestamps are used; a missing period is not filled with invented green conditions.
- The service worker retains only explicitly listed static assets. Live pages, coordinates, alerts, and AI responses are not stored for offline replay.
- AI is optional: keep `GROQ_API_KEY` blank for deterministic local analysis. If enabled, the chosen city, environmental context and user's question may be sent to the configured external provider; avoid personal and medical details. Free-text advice is not cached, and AI responses are marked `no-store`. The model cannot replace deterministic danger gates. Prompts are not a guarantee of safe model output or clinical validity.
- The production compose profile keeps credentials and provider calls in a single API worker. The in-memory per-process attempt budget resets on restart; distributed deployments need a shared quota. See [production Compose settings](production_compose_profile.md).
- CodeRabbit review is published by the [GitHub App](https://docs.coderabbit.ai/platforms/github-com) with `.coderabbit.yaml`; verify the final head's actual review as a separate merge gate.
