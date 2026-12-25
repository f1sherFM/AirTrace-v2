from __future__ import annotations

from types import SimpleNamespace

from core import sentry as sentry_module


def test_sanitize_sentry_event_filters_sensitive_request_fields():
    event = {
        "request": {
            "headers": {"Authorization": "Bearer secret", "X-API-Key": "top-secret"},
            "data": {"lat": 55.7, "lon": 37.6, "chat_id": "5110137438", "safe": "ok"},
            "query_string": "lat=55.7&lon=37.6",
        },
        "extra": {"telegram_bot_token": "token", "safe": "ok"},
        "user": {"chat_id": "5110137438"},
    }

    sanitized = sentry_module.sanitize_sentry_event(event)

    assert sanitized["request"]["headers"]["Authorization"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["request"]["headers"]["X-API-Key"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["request"]["data"]["lat"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["request"]["data"]["lon"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["request"]["data"]["chat_id"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["request"]["data"]["safe"] == "ok"
    assert sanitized["request"]["query_string"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["extra"]["telegram_bot_token"] == "[FILTERED_FOR_PRIVACY]"
    assert sanitized["user"]["chat_id"] == "[FILTERED_FOR_PRIVACY]"


def test_init_sentry_no_dsn_is_noop(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    sentry_module._SENTRY_INITIALIZED = False

    assert sentry_module.init_sentry(app_role="api") is False


def test_init_sentry_uses_sdk_when_configured(monkeypatch):
    calls: list[dict[str, object]] = []

    class StubFastApiIntegration:
        pass

    def stub_init(**kwargs):
        calls.append(kwargs)

    def stub_import_module(name: str):
        if name == "sentry_sdk":
            return SimpleNamespace(init=stub_init)
        if name == "sentry_sdk.integrations.fastapi":
            return SimpleNamespace(FastApiIntegration=StubFastApiIntegration)
        raise ImportError(name)

    monkeypatch.setenv("SENTRY_DSN", "https://example@sentry.invalid/1")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "production")
    monkeypatch.setenv("SENTRY_RELEASE", "airtrace-v2-test")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "0.25")
    monkeypatch.setattr(sentry_module.importlib, "import_module", stub_import_module)
    sentry_module._SENTRY_INITIALIZED = False

    assert sentry_module.init_sentry(app_role="api") is True
    assert len(calls) == 1
    assert calls[0]["dsn"] == "https://example@sentry.invalid/1"
    assert calls[0]["environment"] == "production"
    assert calls[0]["release"] == "airtrace-v2-test"
    assert calls[0]["traces_sample_rate"] == 0.25
    assert calls[0]["send_default_pii"] is False
    assert calls[0]["max_request_body_size"] == "never"
    assert calls[0]["include_local_variables"] is False
    assert calls[0]["before_send"] is sentry_module.sanitize_sentry_event
    assert calls[0]["before_send_transaction"] is sentry_module.sanitize_sentry_transaction
    assert calls[0]["before_breadcrumb"] is sentry_module.sanitize_sentry_breadcrumb
    assert isinstance(calls[0]["integrations"][0], StubFastApiIntegration)


def test_ai_consult_request_body_url_and_error_context_are_private():
    marker = "SYNTHETIC_QUESTION_DO_NOT_SEND"
    event = {
        "event_id": "synthetic-id",
        "level": "error",
        "request": {
            "url": f"https://example.invalid/v3/ai/consult?q={marker}",
            "method": "POST",
            "data": f'{{"question":"{marker}"}}',
            "query_string": f"q={marker}",
            "headers": {"X-Private": marker},
        },
        "extra": {"arbitrary_payload": marker},
        "exception": {"values": [{"type": "ValueError", "value": marker,
                                  "stacktrace": {"frames": [{"vars": {"payload": marker}}]}}]},
        "breadcrumbs": {"values": [{"message": marker}]},
    }
    sanitized = sentry_module.sanitize_sentry_event(event)
    assert marker not in repr(sanitized)
    assert sanitized["event_id"] == "synthetic-id"
    assert sanitized["request"]["url"] == "/v3/ai/consult"
    assert sanitized["exception"]["values"][0]["type"] == "ValueError"
    # Performance traces can carry raw URL, request details and child spans.
    assert sentry_module.sanitize_sentry_transaction(event) is None


def test_other_events_redact_ai_fields_and_remove_private_breadcrumbs():
    marker = "SYNTHETIC_PRIVATE_DETAIL"
    event = {
        "request": {"url": "https://example.invalid/v3/current", "data": {"safe": "ok"}},
        "extra": {"nested": {"user_question": marker, "prompt": marker, "verdict": marker,
                              "q": marker, "safe": "ok"}},
        "breadcrumbs": {"values": [{"data": {"url": f"/v3/ai/consult?q={marker}", "payload": marker}},
                                  {"message": "other operation"}]},
        "spans": [{"description": f"GET /v3/ai/consult?q={marker}", "data": {"body": marker}}],
    }
    cleaned = sentry_module.sanitize_sentry_event(event)
    assert marker not in repr(cleaned)
    assert cleaned["extra"]["nested"]["safe"] == "ok"
    assert cleaned["breadcrumbs"]["values"] == [{"message": "other operation"}]
    assert cleaned["spans"] == []


def test_installed_sentry_sdk_supports_privacy_options():
    # Validate option names without initializing a real DSN or opening a socket.
    from sentry_sdk.consts import DEFAULT_OPTIONS

    assert {"send_default_pii", "max_request_body_size", "include_local_variables",
            "before_send", "before_send_transaction", "before_breadcrumb"} <= DEFAULT_OPTIONS.keys()


def test_sentry_encoded_consultation_alias_is_redacted():
    marker = "SYNTHETIC_QUESTION_FROM_ENCODED_URL"
    event = {
        "request": {"url": f"https://example.invalid/proxy/v3/ai/%63onsult/?%71={marker}",
                    "method": "GET", "data": marker},
        "exception": {"values": [{"type": "ValueError", "value": marker}]},
    }
    cleaned = sentry_module.sanitize_sentry_event(event)
    assert marker not in repr(cleaned)
    assert cleaned["request"]["url"] == "/v3/ai/consult"
    assert sentry_module.sanitize_sentry_transaction(event) is None
    assert sentry_module.sanitize_sentry_breadcrumb({"data": {"url": event["request"]["url"], "body": marker}}) is None


def test_sentry_full_non_ai_request_url_omits_query():
    cleaned = sentry_module.sanitize_sentry_event({"request": {
        "url": "https://example.invalid/v3/current?lat=55.7558&lon=37.6176",
        "query_string": "lat=55.7558&lon=37.6176",
    }})
    assert cleaned["request"]["url"] == "https://example.invalid/v3/current"
    assert "55.7558" not in repr(cleaned) and "37.6176" not in repr(cleaned)
