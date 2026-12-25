#!/usr/bin/env python3
"""AirTrace RU Python SSR app powered directly by the application layer."""

from __future__ import annotations

import io
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates


class UTF8HTMLResponse(HTMLResponse):
    """HTML response with explicit UTF-8 charset."""

    def __init__(self, content: Any = None, **kwargs: Any):
        super().__init__(content=content, **kwargs)
        self.headers["content-type"] = "text/html; charset=utf-8"


ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.env import load_repo_env  # noqa: E402

load_repo_env(root_dir=ROOT_DIR)
from core.access_logging import configure_access_log_privacy  # noqa: E402
from core.sentry import init_sentry  # noqa: E402

configure_access_log_privacy()
init_sentry(app_role="web")

from application.web import (  # noqa: E402
    WebAppService,
    build_alerts_page_context,
    build_city_page_context,
    build_compare_page_context,
    build_history_page_context,
    build_index_context,
    build_running_page_context,
    build_trends_page_context,
    create_csv_export,
    create_json_export,
    format_time,
    get_action_plan,
    get_aqi_class,
    get_nmu_config,
    normalize_api_status,
    prepare_export_data,
    translate_api_status,
    translate_freshness,
    translate_source,
    translate_trend,
)
from api.v3 import router_without_ai as v3_router  # noqa: E402
from api.v3.routes import AIConsultRequest, AIConsultResponse  # noqa: E402
from core.ai_proxy import prime_ai_proxy_gateway, web_visitor_ip  # noqa: E402
from core.privacy import is_ai_consult_path  # noqa: E402
from core.settings import get_cities_mapping  # noqa: E402


CITIES = get_cities_mapping()
air_service = WebAppService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await prime_ai_proxy_gateway(app, role="web")
    try:
        yield
    finally:
        await air_service.close()


WEB_DIR = Path(__file__).resolve().parent
_templates_dir = WEB_DIR / "templates" if (WEB_DIR / "templates").exists() else Path("templates")
_static_dir = WEB_DIR / "static" if (WEB_DIR / "static").exists() else Path("static")

app = FastAPI(title="AirTrace RU Web Interface", lifespan=lifespan)
logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(_templates_dir))
templates.env.globals["encoding"] = "utf-8"
templates.env.globals["format_time"] = format_time
templates.env.globals["translate_api_status"] = translate_api_status
templates.env.globals["translate_source"] = translate_source
templates.env.globals["translate_freshness"] = translate_freshness
templates.env.globals["translate_trend"] = translate_trend
app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")
app.include_router(v3_router)


@app.middleware("http")
async def add_charset_to_html(request: Request, call_next):
    is_consult = is_ai_consult_path(request.url.path)
    if is_consult and request.url.path not in {"/v3/ai/consult", "/v3/ai/consult/"}:
        # Do not let Starlette redirect a URL containing private question text.
        return JSONResponse(status_code=400, content={"detail": "Некорректный путь консультации"}, headers={"Cache-Control": "no-store"})
    try:
        response = await call_next(request)
    except Exception as exc:
        if not is_consult:
            raise
        logger.error("AI consultation failed (%s)", type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "Сервис консультаций недоступен"}, headers={"Cache-Control": "no-store"})
    content_type = response.headers.get("content-type", "")
    if "text/html" in content_type:
        if "charset" not in content_type:
            response.headers["content-type"] = "text/html; charset=utf-8"
        # Risk verdicts and private alert settings must never be replayed as current.
        response.headers["Cache-Control"] = "no-store"
    if is_consult or request.url.path.startswith("/api/alerts/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    if is_ai_consult_path(request.url.path):
        # Pydantic's default error details contain the raw question input.
        return JSONResponse(status_code=422, content={"detail": "Некорректный запрос консультации"}, headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


async def _proxy_ai_consultation(payload: AIConsultRequest, request: Request) -> AIConsultResponse:
    try:
        visitor_ip = web_visitor_ip(request)
        kwargs = {"visitor_ip": visitor_ip} if visitor_ip is not None else {}
        result = await air_service.get_ai_consultation(payload=payload.model_dump(mode="json"), **kwargs)
        return AIConsultResponse.model_validate(result)
    except ValidationError:
        raise HTTPException(status_code=503, detail="Сервис консультаций недоступен") from None


@app.post("/v3/ai/consult/", response_model=AIConsultResponse, include_in_schema=False)
@app.post("/v3/ai/consult", response_model=AIConsultResponse)
async def consult_ai_proxy(payload: AIConsultRequest, request: Request):
    return await _proxy_ai_consultation(payload, request)


@app.get("/v3/ai/consult/", response_model=AIConsultResponse, include_in_schema=False)
@app.get("/v3/ai/consult", response_model=AIConsultResponse)
async def consult_ai_proxy_get(
    request: Request,
    city: str = Query("moscow", max_length=100),
    q: Optional[str] = Query(None, max_length=1000),
    refresh: bool = Query(False),
):
    if q is not None:
        raise HTTPException(status_code=400, detail="Используйте POST для собственного вопроса")
    return await _proxy_ai_consultation(AIConsultRequest(city_key=city, force_refresh=refresh), request)


@app.get("/sw.js")
async def service_worker():
    sw_path = _static_dir / "sw.js"
    if not sw_path.exists():
        raise HTTPException(status_code=404, detail="Service worker not found")
    return FileResponse(
        path=sw_path,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/manifest.json")
async def web_manifest():
    manifest_path = _static_dir / "manifest.json"
    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail="Manifest not found")
    return FileResponse(
        path=manifest_path,
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )

def _render_city_error(request: Request, city: dict[str, Any], error_message: str):
    return templates.TemplateResponse(
        request,
        "error.html",
        {
            "request": request,
            "cities": CITIES,
            "error_message": error_message,
            "city": city,
            "title": f"Ошибка - {city['name']}",
        },
    )


def _build_alert_payload(
    *,
    name: str,
    enabled: Optional[str],
    aqi_threshold: Optional[int],
    nmu_levels: Optional[str],
    cooldown_minutes: int,
    quiet_hours_start: Optional[int],
    quiet_hours_end: Optional[int],
    channel: str,
    chat_id: Optional[str],
    city: Optional[str],
    lat: Optional[float],
    lon: Optional[float],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "enabled": enabled == "on",
        "aqi_threshold": aqi_threshold,
        "nmu_levels": [value.strip() for value in (nmu_levels or "").split(",") if value.strip()],
        "cooldown_minutes": cooldown_minutes,
        "quiet_hours_start": quiet_hours_start,
        "quiet_hours_end": quiet_hours_end,
        "channel": channel,
        "chat_id": chat_id or None,
    }
    if city:
        payload["city"] = city
    elif lat is not None or lon is not None:
        payload["lat"] = lat
        payload["lon"] = lon
    return payload


def _normalize_forecast_hours(value: int) -> int:
    return 48 if value == 48 else 24


@app.get("/", response_class=UTF8HTMLResponse)
async def index(request: Request):
    context = await build_index_context(request=request, service=air_service)
    context["api_status"] = normalize_api_status(context.get("api_status"))
    return templates.TemplateResponse(request, "index.html", context)


@app.get("/city/{city_key}", response_class=UTF8HTMLResponse)
async def city_data(request: Request, city_key: str, forecast_hours: int = Query(24)):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    city = CITIES[city_key]
    forecast_hours = _normalize_forecast_hours(forecast_hours)
    try:
        context = await build_city_page_context(
            request=request,
            service=air_service,
            city_key=city_key,
            city=city,
            forecast_hours=forecast_hours,
        )
        context["aqi_class"] = get_aqi_class(context["data"]["aqi"]["value"])
        context["nmu_config"] = get_nmu_config(context["data"].get("nmu_risk", "low"))
        context["action_plan"] = get_action_plan(context["data"]["aqi"]["value"], context["data"].get("nmu_risk", "low"))
        context["format_time"] = format_time
        return templates.TemplateResponse(request, "city.html", context)
    except HTTPException:
        raise
    except Exception as exc:
        return _render_city_error(request, city, str(exc))


@app.get("/custom", response_class=UTF8HTMLResponse)
async def custom_city_form(
    request: Request,
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lon: Optional[float] = Query(None, ge=-180, le=180),
    city_name: str = Query(""),
    forecast_hours: int = Query(24),
):
    if lat is not None or lon is not None:
        if lat is None or lon is None:
            raise HTTPException(status_code=400, detail="Latitude and longitude must be provided together")

        custom_city = {
            "name": city_name if city_name else f"Coordinates {lat:.2f}, {lon:.2f}",
            "lat": lat,
            "lon": lon,
        }
        try:
            context = await build_city_page_context(
                request=request,
                service=air_service,
                city_key="custom",
                city=custom_city,
                is_custom=True,
                forecast_hours=_normalize_forecast_hours(forecast_hours),
            )
            context["aqi_class"] = get_aqi_class(context["data"]["aqi"]["value"])
            context["nmu_config"] = get_nmu_config(context["data"].get("nmu_risk", "low"))
            context["action_plan"] = get_action_plan(context["data"]["aqi"]["value"], context["data"].get("nmu_risk", "low"))
            context["format_time"] = format_time
            return templates.TemplateResponse(request, "city.html", context)
        except HTTPException:
            raise
        except Exception as exc:
            return _render_city_error(request, custom_city, str(exc))

    health = await air_service.check_health()
    return templates.TemplateResponse(
        request,
        "custom_city.html",
        {
            "request": request,
            "cities": CITIES,
            "api_status": normalize_api_status(health.get("public_status", health.get("status"))),
            "api_reachable": bool(health.get("reachable", False)),
            "title": "AirTrace RU - Произвольный город",
        },
    )


@app.post("/custom", response_class=UTF8HTMLResponse)
async def custom_city_data(
    request: Request,
    lat: float = Form(...),
    lon: float = Form(...),
    city_name: str = Form(""),
):
    if not (-90 <= lat <= 90):
        raise HTTPException(status_code=400, detail="Latitude must be between -90 and 90")
    if not (-180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Longitude must be between -180 and 180")

    custom_city = {
        "name": city_name if city_name else f"Coordinates {lat:.2f}, {lon:.2f}",
        "lat": lat,
        "lon": lon,
    }
    try:
        context = await build_city_page_context(
            request=request,
            service=air_service,
            city_key="custom",
            city=custom_city,
            is_custom=True,
            forecast_hours=24,
        )
        context["aqi_class"] = get_aqi_class(context["data"]["aqi"]["value"])
        context["nmu_config"] = get_nmu_config(context["data"].get("nmu_risk", "low"))
        context["action_plan"] = get_action_plan(context["data"]["aqi"]["value"], context["data"].get("nmu_risk", "low"))
        context["format_time"] = format_time
        return templates.TemplateResponse(request, "city.html", context)
    except HTTPException:
        raise
    except Exception as exc:
        return _render_city_error(request, custom_city, str(exc))


@app.post("/refresh/{city_key}")
async def refresh_city_data(city_key: str):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    return RedirectResponse(url=f"/city/{city_key}", status_code=303)


@app.get("/history/{city_key}", response_class=UTF8HTMLResponse)
async def history_page(request: Request, city_key: str, range: str = Query("24h", pattern="^(24h|7d|30d)$")):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    context = await build_history_page_context(
        request=request,
        service=air_service,
        city_key=city_key,
        city=CITIES[city_key],
        range_preset=range,
    )
    context["format_time"] = format_time
    return templates.TemplateResponse(request, "history.html", context)


@app.get("/history/custom", response_class=UTF8HTMLResponse)
async def history_custom_page(
    request: Request,
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    city_name: str = Query("Custom Location"),
    range: str = Query("24h", pattern="^(24h|7d|30d)$"),
):
    city = {"name": city_name, "lat": lat, "lon": lon}
    context = await build_history_page_context(
        request=request,
        service=air_service,
        city_key="custom",
        city=city,
        range_preset=range,
        is_custom=True,
    )
    context["format_time"] = format_time
    return templates.TemplateResponse(request, "history.html", context)


@app.get("/trends/{city_key}", response_class=UTF8HTMLResponse)
async def trends_page(request: Request, city_key: str, range: str = Query("7d", pattern="^(7d|30d)$")):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    context = await build_trends_page_context(
        request=request,
        service=air_service,
        city_key=city_key,
        city=CITIES[city_key],
        range_preset=range,
    )
    return templates.TemplateResponse(request, "trends.html", context)


@app.get("/trends/custom", response_class=UTF8HTMLResponse)
async def trends_custom_page(
    request: Request,
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    city_name: str = Query("Custom Location"),
    range: str = Query("7d", pattern="^(7d|30d)$"),
):
    city = {"name": city_name, "lat": lat, "lon": lon}
    context = await build_trends_page_context(
        request=request,
        service=air_service,
        city_key="custom",
        city=city,
        range_preset=range,
        is_custom=True,
    )
    return templates.TemplateResponse(request, "trends.html", context)


@app.get("/running", response_class=UTF8HTMLResponse)
async def running_default_page(request: Request, city: Optional[str] = Query(None)):
    """Outdoor cardio & running/walking analysis page (AirTrace v3.5)."""
    city_key = (city or "moscow").strip().lower()
    context = await build_running_page_context(
        request=request,
        service=air_service,
        city_key=city_key,
    )
    return templates.TemplateResponse(request, "running.html", context)


@app.get("/running/{city_slug}", response_class=UTF8HTMLResponse)
async def running_city_page(request: Request, city_slug: str):
    """Outdoor cardio & running/walking analysis page for specific city (AirTrace v3.5)."""
    context = await build_running_page_context(
        request=request,
        service=air_service,
        city_key=city_slug,
    )
    return templates.TemplateResponse(request, "running.html", context)


@app.get("/compare", response_class=UTF8HTMLResponse)
async def compare_cities_page(request: Request, cities: str = Query("moscow,spb")):
    city_keys = [value.strip().lower() for value in cities.split(",") if value.strip()]
    context = await build_compare_page_context(request=request, service=air_service, city_keys=city_keys)
    return templates.TemplateResponse(request, "compare.html", context)


@app.get("/alerts/settings", response_class=UTF8HTMLResponse)
async def alert_settings_page(request: Request):
    context = await build_alerts_page_context(
        request=request,
        service=air_service,
        flash_status=request.query_params.get("status"),
        flash_message=request.query_params.get("message"),
    )
    return templates.TemplateResponse(request, "alerts.html", context)


@app.get("/api/alerts/digest-preview")
async def alert_digest_preview_api(
    city_key: Optional[str] = Query(None),
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lon: Optional[float] = Query(None, ge=-180, le=180),
):
    return await air_service.get_daily_digest(city=city_key or None, lat=lat, lon=lon)


@app.post("/api/alerts/digest-deliver")
async def alert_digest_deliver_api(
    chat_id: str = Form(...),
    city_key: Optional[str] = Form(None),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
):
    return await air_service.deliver_daily_digest(chat_id=chat_id, city=city_key or None, lat=lat, lon=lon)


@app.post("/alerts/settings/create")
async def alert_settings_create(
    name: str = Form(...),
    enabled: Optional[str] = Form(None),
    city: Optional[str] = Form(None),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
    aqi_threshold: Optional[int] = Form(None),
    nmu_levels: Optional[str] = Form(None),
    cooldown_minutes: int = Form(60),
    quiet_hours_start: Optional[int] = Form(None),
    quiet_hours_end: Optional[int] = Form(None),
    channel: str = Form("telegram"),
    chat_id: Optional[str] = Form(None),
):
    try:
        payload = _build_alert_payload(
            name=name,
            enabled=enabled,
            aqi_threshold=aqi_threshold,
            nmu_levels=nmu_levels,
            cooldown_minutes=cooldown_minutes,
            quiet_hours_start=quiet_hours_start,
            quiet_hours_end=quiet_hours_end,
            channel=channel,
            chat_id=chat_id,
            city=city,
            lat=lat,
            lon=lon,
        )
        await air_service.create_alert_rule(payload)
        query = urlencode({"status": "success", "message": "Подписка сохранена."})
    except HTTPException as exc:
        query = urlencode({"status": "error", "message": str(exc.detail)})
    except Exception:
        logger.exception("Failed to create alert rule from SSR UI")
        query = urlencode({"status": "error", "message": "Не удалось создать подписку."})
    return RedirectResponse(url=f"/alerts/settings?{query}", status_code=303)


@app.post("/alerts/settings/update/{rule_id}")
async def alert_settings_update(
    rule_id: str,
    name: str = Form(...),
    enabled: Optional[str] = Form(None),
    city: Optional[str] = Form(None),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
    aqi_threshold: Optional[int] = Form(None),
    nmu_levels: Optional[str] = Form(None),
    cooldown_minutes: int = Form(60),
    quiet_hours_start: Optional[int] = Form(None),
    quiet_hours_end: Optional[int] = Form(None),
    channel: str = Form("telegram"),
    chat_id: Optional[str] = Form(None),
):
    try:
        payload = _build_alert_payload(
            name=name,
            enabled=enabled,
            aqi_threshold=aqi_threshold,
            nmu_levels=nmu_levels,
            cooldown_minutes=cooldown_minutes,
            quiet_hours_start=quiet_hours_start,
            quiet_hours_end=quiet_hours_end,
            channel=channel,
            chat_id=chat_id,
            city=city,
            lat=lat,
            lon=lon,
        )
        await air_service.update_alert_rule(rule_id, payload)
        query = urlencode({"status": "success", "message": "Подписка обновлена."})
    except HTTPException as exc:
        query = urlencode({"status": "error", "message": str(exc.detail)})
    except Exception:
        logger.exception("Failed to update alert rule from SSR UI")
        query = urlencode({"status": "error", "message": "Не удалось обновить подписку."})
    return RedirectResponse(url=f"/alerts/settings?{query}", status_code=303)


@app.post("/alerts/settings/delete/{rule_id}")
async def alert_settings_delete(rule_id: str):
    try:
        await air_service.delete_alert_rule(rule_id)
        query = urlencode({"status": "success", "message": "Подписка удалена."})
    except HTTPException as exc:
        query = urlencode({"status": "error", "message": str(exc.detail)})
    except Exception:
        logger.exception("Failed to delete alert rule from SSR UI")
        query = urlencode({"status": "error", "message": "Не удалось удалить подписку."})
    return RedirectResponse(url=f"/alerts/settings?{query}", status_code=303)


@app.post("/alerts/settings/test/{rule_id}")
async def alert_settings_test_delivery(rule_id: str):
    try:
        results = await air_service.send_test_alert(rule_id)
        if not results:
            query = urlencode(
                {
                    "status": "error",
                    "message": "Тест выполнен, но активных событий для отправки нет. Для smoke test можно временно поставить AQI = 0.",
                }
            )
        else:
            first = results[0]
            status = first.get("status", "unknown") if isinstance(first, dict) else getattr(first, "status", "unknown")
            attempts = first.get("attempts", 0) if isinstance(first, dict) else getattr(first, "attempts", 0)
            query = urlencode(
                {
                    "status": "success" if status == "sent" else "error",
                    "message": f"Тестовая отправка завершена: status={status}, attempts={attempts}.",
                }
            )
    except HTTPException as exc:
        query = urlencode({"status": "error", "message": str(exc.detail)})
    except Exception:
        logger.exception("Failed to send test alert from SSR UI")
        query = urlencode({"status": "error", "message": "Не удалось выполнить тестовую отправку."})
    return RedirectResponse(url=f"/alerts/settings?{query}", status_code=303)


@app.get("/v3/cities")
async def v3_cities_web(q: Optional[str] = Query(None), limit: int = Query(100, ge=1, le=100)):
    from application.queries.cities import search_cities
    return search_cities(query=q, limit=limit)


@app.get("/api/health")
async def api_health():
    backend_health = await air_service.check_health()
    backend_status = normalize_api_status(backend_health.get("status"))
    public_status = normalize_api_status(backend_health.get("public_status", backend_health.get("status")))
    reachable = bool(backend_health.get("reachable", False))
    return {
        "status": public_status if reachable else "unhealthy",
        "timestamp": datetime.now().isoformat(),
        "backend_api": backend_status,
        "public_status": public_status,
        "backend_reachable": reachable,
        "cities_available": len(CITIES),
    }


@app.get("/api/historical/{city_key}")
@app.get("/api/timeseries/{city_key}")
async def get_timeseries_data_api(city_key: str, hours: int = Query(24, ge=1, le=168)):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    city = CITIES[city_key]
    time_series_data = await air_service.get_time_series_data(city["lat"], city["lon"], hours)
    if not time_series_data:
        raise HTTPException(status_code=503, detail="No forecast data available")
    return {
        "city": city["name"],
        "source": "forecast",
        "period_hours_requested": hours,
        "period_hours_available": len(time_series_data),
        "data_points": len(time_series_data),
        "data": time_series_data,
    }


@app.get("/api/history/{city_key}")
async def get_history_data_api(city_key: str, period: str = Query("24h", pattern="^(24h|7d|30d)$")):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    city = CITIES[city_key]
    data = await air_service.get_history_data(
        city_key=city_key,
        lat=city["lat"],
        lon=city["lon"],
        range_preset=period,
        page_size=200,
    )
    return {
        "city": city["name"],
        "source": "history",
        "range": period,
        "data_points": len(data.get("items", [])),
        "data": data.get("items", []),
    }


@app.get("/api/historical-custom")
@app.get("/api/timeseries-custom")
async def get_timeseries_custom_data_api(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    city_name: str = Query("Custom Location"),
    hours: int = Query(24, ge=1, le=168),
):
    time_series_data = await air_service.get_time_series_data(lat, lon, hours)
    if not time_series_data:
        raise HTTPException(status_code=503, detail="No forecast data available")
    return {
        "city": city_name,
        "coordinates": {"lat": lat, "lon": lon},
        "source": "forecast",
        "period_hours_requested": hours,
        "period_hours_available": len(time_series_data),
        "data_points": len(time_series_data),
        "data": time_series_data,
    }


@app.get("/api/history-custom")
async def get_history_custom_data_api(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    city_name: str = Query("Custom Location"),
    period: str = Query("24h", pattern="^(24h|7d|30d)$"),
):
    data = await air_service.get_history_data(
        lat=lat,
        lon=lon,
        range_preset=period,
        page_size=200,
    )
    return {
        "city": city_name,
        "coordinates": {"lat": lat, "lon": lon},
        "source": "history",
        "range": period,
        "data_points": len(data.get("items", [])),
        "data": data.get("items", []),
    }


@app.get("/export/{city_key}")
async def export_city_data(
    city_key: str,
    format: str = Query(..., pattern="^(csv|json)$"),
    hours: int = Query(24, ge=1, le=168),
):
    if city_key not in CITIES:
        raise HTTPException(status_code=404, detail="City not found")
    city = CITIES[city_key]
    time_series_data = await air_service.get_time_series_data(city["lat"], city["lon"], hours)
    if not time_series_data:
        raise HTTPException(status_code=503, detail="No export data available")
    export_data = prepare_export_data(time_series_data, city["name"])
    if format == "csv":
        content = create_csv_export(export_data)
        media_type = "text/csv"
        filename = f"airtrace_ru_{city_key}_{hours}h_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    else:
        content = create_json_export(export_data)
        media_type = "application/json"
        filename = f"airtrace_ru_{city_key}_{hours}h_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    return StreamingResponse(io.StringIO(content), media_type=media_type, headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.get("/export-custom")
async def export_custom_data(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    city_name: str = Query("Custom Location"),
    format: str = Query(..., pattern="^(csv|json)$"),
    hours: int = Query(24, ge=1, le=168),
):
    time_series_data = await air_service.get_time_series_data(lat, lon, hours)
    if not time_series_data:
        raise HTTPException(status_code=503, detail="No export data available")
    export_data = prepare_export_data(time_series_data, city_name)
    if format == "csv":
        content = create_csv_export(export_data)
        media_type = "text/csv"
        filename = f"airtrace_ru_custom_{lat}_{lon}_{hours}h_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    else:
        content = create_json_export(export_data)
        media_type = "application/json"
        filename = f"airtrace_ru_custom_{lat}_{lon}_{hours}h_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    return StreamingResponse(io.StringIO(content), media_type=media_type, headers={"Content-Disposition": f"attachment; filename={filename}"})

if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    uvicorn.run("web_app:app", host="0.0.0.0", port=3000, reload=True, log_level="info")
