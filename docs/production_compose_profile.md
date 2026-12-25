# Production Docker Profile

This guide documents the production compose profile introduced in Issue #26.

## What is included

- `api`: FastAPI backend on `:8000`
- `web`: server-rendered web UI on `:3000`
- `redis`: cache/state backend required by API
- `db`: PostgreSQL service available in optional profile `with-db`

All services use `restart: unless-stopped` and have healthchecks.

## Start (standard)

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

Set production env first. At minimum:

- `SENTRY_DSN`
- `SENTRY_ENVIRONMENT`
- `SENTRY_RELEASE`
- `ALERTS_API_KEY`
- `TELEGRAM_BOT_TOKEN`

## AI advisor (optional)

Leave `GROQ_API_KEY` blank for the deterministic local advisor. If you choose to enable an external provider, set the key in `.env.production` and launch using `docker compose --env-file .env.production -f docker-compose.prod.yml up -d --build` (add `--profile with-db` if required). Compose passes this key and the AI settings to the API service only; the SSR web service forwards advice requests over the internal `API_BASE_URL`.

`AI_DAILY_RATE_LIMIT` currently limits provider attempts in a single API process, not a distributed or persistent quota. The supplied profile uses one API worker; use a shared quota implementation before scaling to multiple API workers/replicas. Restarting that process resets its in-memory quota. Keep free-text questions free of personal and medical details when using an external provider.

### Access-log privacy

Both API and web app bootstraps remove query strings from Uvicorn access records (including direct CLI, reload, Docker/Compose and local launchers). Access logs retain client, method, path, HTTP version and status, but not private questions or coordinates. Do not send free-text questions in URLs even when the API rejects them, or enable request-body/ASGI trace logging in production.

Reverse proxies, CDNs, gateways and external access-log collectors run outside this repository's control. Configure them to omit query strings and request bodies before exposing the service publicly. For example, an Nginx `http`-level log format can use `$request_method $uri $server_protocol` instead of `$request` or `$request_uri`, and omit the referrer; then select that format via `access_log` in the relevant server blocks. Verify your actual proxy logs with a synthetic query before deployment.

Pull request reviews are performed by the [CodeRabbit GitHub App](https://docs.coderabbit.ai/platforms/github-com) with `.coderabbit.yaml`. The retired/unavailable `coderabbitai/ai-pr-reviewer@latest` action is not needed. Before merging, verify the actual CodeRabbit review on the final PR commit alongside GitHub CI.

## Start with DB profile

```bash
docker compose -f docker-compose.prod.yml --profile with-db up -d --build
```

## Verify health

```bash
docker compose -f docker-compose.prod.yml ps
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:3000/
```

## Stop

```bash
docker compose -f docker-compose.prod.yml down
```

To remove volumes too:

```bash
docker compose -f docker-compose.prod.yml down -v
```

## Related docs

- `docs/vps_deployment_runbook.md`
- `.env.production.example`
- `Dockerfile.api`
