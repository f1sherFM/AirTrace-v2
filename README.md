# AirTrace v3 (Evolution from v2)

[![CI](https://github.com/f1sherFM/AirTrace-v2/actions/workflows/ci.yml/badge.svg)](https://github.com/f1sherFM/AirTrace-v2/actions/workflows/ci.yml)
[![Production Assets](https://github.com/f1sherFM/AirTrace-v2/actions/workflows/compose-assets.yml/badge.svg)](https://github.com/f1sherFM/AirTrace-v2/actions/workflows/compose-assets.yml)
![Python](https://img.shields.io/badge/python-3.13-3776AB.svg?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-SSR%20%2B%20API-009688.svg?logo=fastapi&logoColor=white)
![Postgres](https://img.shields.io/badge/Postgres-16-336791.svg?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D.svg?logo=redis&logoColor=white)
![Status](https://img.shields.io/badge/status-v3.6%20beta-0d9488)

Standalone repository for the AirTrace platform: `v3` API and Lifestyle Advisory Engine, 75+ Russian cities catalog, interactive SVG charts, Python SSR web app, Postgres-backed alerts, Telegram delivery, and production deployment assets.

## What's New in AirTrace v3

- **75+ Russian Cities & Smart Search**: Instant fuzzy search across major industrial, regional, and population centers with Cyrillic/Latin transliteration support.
- **Domain Lifestyle & Health Advisory Engine**: Provides non-clinical, informational guidance for outdoor activities, ventilation, air filtration and sensitive groups. Unverified observations do not produce positive advice.
- **Interactive SVG Forecast Timeline**: Beautiful responsive hourly charts with colored AQI threshold bands, hover tooltips, and zero runtime dependencies.
- **National Air Quality Ranking**: Comparative overview of cities with verified measurements; coverage varies by data availability.
- **Cardio dashboard and optional AI advisor**: Informational RunScore estimates using aligned air/weather data and optional external AI for general questions; neither provides a guarantee of safety.
- **LocalStorage Favorites**: Star favorite cities for one-click access in the header.
- **Public API v3**:
  - `GET /v3/cities`: Search and catalog of 75+ cities.
  - `GET /v3/cities/ranking`: National air quality ranking.
  - `GET /v3/activities/advice`: Informational activity advice; unverified data is indicated as unavailable.
  - `GET /v3/current`: Current air quality with city-name resolution (`?city=kazan`).
  - `GET /v3/forecast`: Verified forecast with peak AQI and a nullable lower-risk period (`safest_hour`); no forecast guarantees personal safety.
  - `GET /v3/history` & `GET /v3/trends`: Historical and trend data.
  - `GET /v3/cardio/{city}`: Environmental cardio analysis; unavailable if required telemetry is missing.
  - `POST /v3/ai/consult`: General questions (up to 1,000 characters); `GET` is for generic advice only.
  - Existing v1/v2 endpoints retained; focused regression tests check compatibility.
- Details: [docs/airtrace_v3_release.md](docs/airtrace_v3_release.md)

## Data and privacy

AirTrace is an environmental information service, not a medical assessment. AQI, forecast windows, and RunScore are estimates; use local warnings and individual medical guidance where applicable. When reliable inputs are unavailable, advice is marked unavailable instead of inventing a favorable measurement. The PWA caches static assets, not live risk assessments or private pages.

The optional AI provider receives the selected city, environmental context and submitted question when enabled. Do not enter personal or medical details. Leave `GROQ_API_KEY` blank to use deterministic rules; see [production settings](docs/production_compose_profile.md) for the per-process quota and credential handling.

## Live Status

- Production domain: [https://nande.webhop.me](https://nande.webhop.me)
- Web UI: [https://nande.webhop.me](https://nande.webhop.me)
- API docs: [https://nande.webhop.me/docs](https://nande.webhop.me/docs)
- Health: [https://nande.webhop.me/v3/health](https://nande.webhop.me/v3/health)

## Architecture

```text
api/v1/            legacy compatibility adapter
api/v2/            stable public v2 API
api/v3/            AirTrace v3 public API (search, ranking, advisory, current, forecast)
application/       use cases, queries (cities, ranking, health, readonly), SSR web layer
domain/            AQI, NMU, advisory engine, confidence, pollutants
infrastructure/    DB, repositories, cache, providers
core/              app factory, lifecycle, settings, validation
web/               Python SSR app, templates, static assets, SVG chart engine
config/            runtime config and expanded 75+ cities mapping
docs/              roadmap, ADRs, v3 release spec, ops and deployment docs
tests/             regression, contract, SSR, v3 tests, migration gates
```

## Quick Start

### Local setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python start_app.py
```

After startup:

- API: [http://localhost:8000](http://localhost:8000)
- Web: [http://localhost:3000](http://localhost:3000)
- Swagger: [http://localhost:8000/docs](http://localhost:8000/docs)

### Local env

The repo supports local `.env` loading. Typical local variables:

```env
ALERTS_API_KEY=...
TELEGRAM_BOT_TOKEN=...
SENTRY_DSN=...
API_BASE_URL=http://127.0.0.1:8000
GROQ_API_KEY=
```

### Production

Main deployment assets:

- [docker-compose.prod.yml](docker-compose.prod.yml)
- [Dockerfile.api](Dockerfile.api)
- [.env.production.example](.env.production.example)
- [docs/vps_deployment_runbook.md](docs/vps_deployment_runbook.md)

## Repository Notes

- `main` is the active branch for `AirTrace-v2`
- this repository is the primary home for ongoing `v2` work
- the original `Airtrace-RU` repo is now the legacy/historical reference

Split provenance:

- source repository: [Airtrace-RU](https://github.com/f1sherFM/Airtrace-RU)
- source branch: `airtrace-v2`
- source commit: `e1170d8b53c35f6d4f00dccfaa49133cf5d205a6`
- details: [docs/repository_provenance.md](docs/repository_provenance.md)

## Key Docs

- [docs/public_api_v2.md](docs/public_api_v2.md)
- [docs/production_compose_profile.md](docs/production_compose_profile.md)
- [docs/vps_deployment_runbook.md](docs/vps_deployment_runbook.md)
- [docs/post_deploy_hardening.md](docs/post_deploy_hardening.md)
- [openapi/airtrace-v2.openapi.json](openapi/airtrace-v2.openapi.json)

## Testing

Examples:

```powershell
.\.venv\Scripts\python -m pytest tests\test_stage0_ssr_smoke.py -q
.\.venv\Scripts\python -m pytest tests\test_v2_contract.py -q
.\.venv\Scripts\python -m pytest tests\test_stage5_alerts_ui.py -q
```

CI checks Python compilation, the legacy and v3 focused Python regressions with network sockets blocked, JavaScript/service-worker regressions on Node 22, and production compose assets. This is not a full live-provider, clinical, or deployment validation. The separate CodeRabbit GitHub App review must cover the final PR commit before merge.

## Current Focus

- post-deploy hardening
- alerts UX polish
- continued cleanup of remaining legacy weight inside `v2`
