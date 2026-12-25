"""Optional Sentry bootstrap with privacy-aware event sanitization."""

from __future__ import annotations

import importlib
import logging
import os
from typing import Any
from urllib.parse import unquote

logger = logging.getLogger(__name__)

_SENTRY_INITIALIZED = False
_REDACTED = "[FILTERED_FOR_PRIVACY]"

_SENSITIVE_KEYWORDS = {
    "alerts_api_key",
    "api_key",
    "authorization",
    "chat_id",
    "coordinates",
    "cookie",
    "dsn",
    "lat",
    "latitude",
    "lon",
    "longitude",
    "question",
    "prompt",
    "verdict",
    "set-cookie",
    "telegram_bot_token",
    "token",
    "x-api-key",
}


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    return normalized == "q" or any(keyword.replace("-", "_") in normalized for keyword in _SENSITIVE_KEYWORDS)


_AI_CONSULT_PATH = "/v3/ai/consult"


def _contains_ai_route(value: Any) -> bool:
    """Detect consultation references without retaining a user-provided query."""
    if isinstance(value, str):
        return _AI_CONSULT_PATH in unquote(value).lower()
    if isinstance(value, dict):
        return any(_contains_ai_route(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_contains_ai_route(item) for item in value)
    return False


def _is_ai_request_event(event: dict[str, Any]) -> bool:
    request = event.get("request") or {}
    return _contains_ai_route(event.get("transaction")) or (
        isinstance(request, dict) and _contains_ai_route(request.get("url"))
    )


def _sanitize_value(key: str | None, value: Any) -> Any:
    if key and _is_sensitive_key(key):
        return _REDACTED
    if isinstance(value, str) and _contains_ai_route(value):
        # Includes legacy GET URLs with a private query string and HTTP
        # breadcrumb descriptions containing those URLs.
        return _REDACTED
    if isinstance(value, dict):
        return {nested_key: _sanitize_value(str(nested_key), nested_value) for nested_key, nested_value in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(key, item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_value(key, item) for item in value)
    return value


def _sanitize_ai_error(event: dict[str, Any]) -> dict[str, Any]:
    """Keep basic error metadata but omit arbitrary text from a sensitive route."""
    safe = {
        key: event[key]
        for key in ("event_id", "timestamp", "platform", "level", "release", "environment")
        if key in event
    }
    safe["transaction"] = _AI_CONSULT_PATH
    request = event.get("request") or {}
    if not isinstance(request, dict):
        request = {}
    safe["request"] = {
        "url": _AI_CONSULT_PATH,
        "method": request.get("method") if request.get("method") in ("GET", "POST") else "UNKNOWN",
        "data": _REDACTED,
        "query_string": _REDACTED,
    }
    # Validation/transport exceptions may embed the entire question, regardless
    # of field names. Preserve exception types, never messages or stack locals.
    values = (event.get("exception") or {}).get("values", [])
    if values:
        safe["exception"] = {"values": [
            {"type": item.get("type", "Error"), "value": _REDACTED}
            for item in values if isinstance(item, dict)
        ]}
    else:
        safe["message"] = "AI consultation event (private details omitted)"
    return safe


def sanitize_sentry_breadcrumb(crumb: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if _contains_ai_route(crumb):
        return None
    return _sanitize_value(None, crumb)


def sanitize_sentry_transaction(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if _is_ai_request_event(event):
        return None
    return sanitize_sentry_event(event, hint)


def sanitize_sentry_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    if _is_ai_request_event(event):
        return _sanitize_ai_error(event)
    sanitized = dict(event)

    request = dict(sanitized.get("request") or {})
    if request:
        url = request.get("url")
        # Sentry may store a full request URL in addition to query_string.
        # Keep the route only, including for non-AI requests with coordinates.
        if isinstance(url, str):
            url = url.partition("?")[0].partition("#")[0]
        request["url"] = _sanitize_value("url", url)
        request["headers"] = _sanitize_value("headers", request.get("headers"))
        request["data"] = _sanitize_value("data", request.get("data"))
        request["cookies"] = _sanitize_value("cookies", request.get("cookies"))
        request["query_string"] = _REDACTED if request.get("query_string") else request.get("query_string")
        sanitized["request"] = request

    if isinstance(sanitized.get("spans"), list):
        sanitized["spans"] = [span for span in sanitized["spans"] if not _contains_ai_route(span)]
    for key in ("extra", "contexts", "user", "tags", "exception", "spans", "logentry"):
        if key in sanitized:
            sanitized[key] = _sanitize_value(key, sanitized[key])
    if "breadcrumbs" in sanitized:
        breadcrumbs = sanitized["breadcrumbs"]
        if isinstance(breadcrumbs, dict):
            sanitized["breadcrumbs"] = {**breadcrumbs, "values": [
                clean for crumb in breadcrumbs.get("values", [])
                if (clean := sanitize_sentry_breadcrumb(crumb)) is not None
            ]}

    return sanitized


def _get_traces_sample_rate() -> float:
    raw = os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0")
    try:
        return float(raw)
    except ValueError:
        logger.warning("Invalid SENTRY_TRACES_SAMPLE_RATE=%r, falling back to 0", raw)
        return 0.0


def init_sentry(*, app_role: str) -> bool:
    global _SENTRY_INITIALIZED

    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False

    if _SENTRY_INITIALIZED:
        return True

    try:
        sentry_sdk = importlib.import_module("sentry_sdk")
        fastapi_module = importlib.import_module("sentry_sdk.integrations.fastapi")
    except ImportError:
        logger.warning("Sentry requested but sentry-sdk is not installed")
        return False

    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT", "development"),
        release=os.getenv("SENTRY_RELEASE", "airtrace-v2"),
        traces_sample_rate=_get_traces_sample_rate(),
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,
        before_send=sanitize_sentry_event,
        before_send_transaction=sanitize_sentry_transaction,
        before_breadcrumb=sanitize_sentry_breadcrumb,
        integrations=[fastapi_module.FastApiIntegration()],
    )
    _SENTRY_INITIALIZED = True
    logger.info("Sentry initialized for %s", app_role)
    return True
