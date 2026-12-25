"""Remote AI must fail closed on an unqualified proxy hop/configuration."""

import hashlib
from unittest.mock import AsyncMock

import pytest

from application.queries.ai_consult import get_ai_consultation
from infrastructure.ai import AirTraceAIAdvisor
from tests.test_v3_ai_quota_fairness import mock_provider, report


# Separate synthetic secrets, never used for external authentication.
ALERT_KEY = hashlib.sha256(b"synthetic-alert-credential").hexdigest()
OTHER_ALERT_KEY = hashlib.sha256(b"another-alert-credential").hexdigest()
PROXY_KEY = hashlib.sha256(b"dedicated-proxy-secret").hexdigest()


@pytest.fixture(autouse=True)
def reset_proxy_env(monkeypatch):
    for name in (
        "AIRTRACE_AI_PROXY_SECRET", "AI_REQUIRE_PROXY_SECRET",
        "ALERTS_API_KEY", "ALERTS_API_KEYS",
    ):
        monkeypatch.delenv(name, raising=False)


def _advisor(key="synthetic-provider-key"):
    return AirTraceAIAdvisor(
        api_key=key, base_url="https://provider.invalid/v1",
        daily_limit=5, client_daily_limit=2,
    )


@pytest.mark.parametrize("secret_case", ["missing", "weak", "equal", "rotated_equal"])
async def test_production_misconfiguration_blocks_remote_without_charging_quota(
    monkeypatch, secret_case
):
    monkeypatch.setenv("AI_REQUIRE_PROXY_SECRET", "true")
    monkeypatch.setenv("ALERTS_API_KEY", ALERT_KEY)
    monkeypatch.setenv("ALERTS_API_KEYS", f"{OTHER_ALERT_KEY}, {ALERT_KEY}")
    if secret_case != "missing":
        monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", {
            "weak": "short",
            "equal": f" {ALERT_KEY} ",
            "rotated_equal": OTHER_ALERT_KEY,
        }[secret_case])
    captured = mock_provider(monkeypatch)
    advisor = _advisor()
    kwargs = {
        "city_name": "Москва", "city_key": "moscow", "report": report(),
        "client_key": "synthetic-visitor-bucket",
    }
    for question in (None, "Synthetic general question"):
        outcome = await advisor.consult(**kwargs, user_question=question)
        assert outcome["model"] == "airtrace-expert-rules (invalid proxy configuration)"
        assert "не подтверждена конфигурация прокси" in outcome["verdict"]
        if question:
            assert "не передавался внешней модели" in outcome["verdict"]
        assert not outcome["cached"]
        assert outcome["remaining_daily"] == 2
    assert not captured
    assert not advisor._cache and not advisor._requests and not advisor._client_requests


async def test_valid_production_secret_and_verified_hop_allow_remote_but_invalid_hop_cannot_read_cache(monkeypatch):
    monkeypatch.setenv("AI_REQUIRE_PROXY_SECRET", "true")
    monkeypatch.setenv("ALERTS_API_KEY", ALERT_KEY)
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", PROXY_KEY)
    captured = mock_provider(monkeypatch)
    advisor = _advisor()
    kwargs = {"city_name": "Москва", "city_key": "moscow", "report": report()}
    first = await advisor.consult(**kwargs, client_key="verified-client")
    assert first["model"] == advisor.model
    assert first["remaining_daily"] == 1
    assert len(captured) == 1

    # An unverified SSR identity may not receive a model answer already cached
    # for the same generic city/report, and may not replace that cache entry.
    denied = await advisor.consult(**kwargs, client_key="proxy-peer", allow_remote=False)
    assert denied["model"] == "airtrace-expert-rules (invalid proxy configuration)"
    assert not denied["cached"]
    assert denied["remaining_daily"] == 2
    assert "Synthetic informational response" not in denied["verdict"]
    assert len(captured) == 1
    assert len(advisor._requests) == 1
    assert advisor._client_requests.keys() == {
        hashlib.sha256(b"verified-client").hexdigest()
    }

    # Even a direct request cannot replay a remote cached response if an
    # operator misconfiguration is detected while require-proxy mode is on.
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", ALERT_KEY)
    denied_again = await advisor.consult(**kwargs, client_key="verified-client")
    assert denied_again["model"] == "airtrace-expert-rules (invalid proxy configuration)"
    assert not denied_again["cached"]
    assert len(captured) == 1
    assert len(advisor._requests) == 1

    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", PROXY_KEY)
    allowed = await advisor.consult(**kwargs, client_key="verified-client")
    assert allowed["model"] == advisor.model and allowed["cached"]
    assert len(captured) == 1


@pytest.mark.parametrize("explicit_disabled", [None, "false"])
async def test_unflagged_standalone_direct_api_does_not_require_proxy_secret(monkeypatch, explicit_disabled):
    if explicit_disabled is not None:
        monkeypatch.setenv("AI_REQUIRE_PROXY_SECRET", explicit_disabled)
    captured = mock_provider(monkeypatch)
    advisor = _advisor()
    result = await advisor.consult(city_name="Москва", city_key="moscow", report=report(), client_key="direct")
    assert result["model"] == advisor.model
    assert result["remaining_daily"] == 1
    assert len(captured) == 1


async def test_plain_local_mode_does_not_require_a_secret_even_in_compose(monkeypatch):
    monkeypatch.setenv("AI_REQUIRE_PROXY_SECRET", "true")
    captured = mock_provider(monkeypatch)
    advisor = _advisor(key="")
    result = await advisor.consult(
        city_name="Москва", city_key="moscow", report=report(),
        client_key="direct", allow_remote=False, user_question="Synthetic general question",
    )
    assert result["model"] == "airtrace-expert-rules"
    assert "не подтверждена конфигурация прокси" not in result["verdict"]
    assert "не передавался внешней модели" in result["verdict"]
    assert result["remaining_daily"] == 2
    assert not captured and not advisor._requests


async def test_query_propagates_route_remote_permission(monkeypatch):
    consultation = AsyncMock(return_value={
        "verdict": "Local", "model": "airtrace-expert-rules", "cached": False,
        "remaining_daily": 2, "generated_at": "2026-01-01T10:00:00+00:00",
    })
    monkeypatch.setattr("application.queries.ai_consult.ai_advisor.consult", consultation)
    monkeypatch.setattr("application.queries.ai_consult.get_city_cardio_analysis", AsyncMock(return_value=report()))
    result = await get_ai_consultation("moscow", client_key="synthetic", allow_remote=False)
    assert result["city_key"] == "moscow"
    assert consultation.await_args.kwargs["allow_remote"] is False
    assert consultation.await_args.kwargs["client_key"] == "synthetic"
