"""Offline concurrency regressions for per-visitor and global provider budgets."""

import asyncio
import hashlib

import httpx
import pytest

from domain.cardio import analyze_city_cardio
from infrastructure.ai import AirTraceAIAdvisor


def report():
    return analyze_city_cardio(
        city_key="moscow", city_name="Москва", region="Москва",
        current_aqi=20, pollutants={"pm2_5": 5.0, "pm10": 10.0},
        weather_data={
            "temperature": 10.0, "apparent_temperature": 10.0,
            "precipitation": 0.0, "weather_code": 0, "wind_speed": 5.0,
        },
        hourly_forecast=[],
    )


def mock_provider(monkeypatch, *, fail=False):
    captured = []

    async def post(self, url, *, headers, json):
        captured.append(json)
        await asyncio.sleep(0)
        if fail:
            raise httpx.ReadTimeout("synthetic response timeout")
        return httpx.Response(
            200, request=httpx.Request("POST", url),
            json={"choices": [{
                "message": {"content": "Synthetic informational response"},
                "finish_reason": "stop",
            }]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return captured


async def test_one_visitor_cannot_exhaust_global_budget_or_charge_another(monkeypatch):
    captured = mock_provider(monkeypatch)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", daily_limit=4, client_daily_limit=2)
    kwargs = {"city_name": "Москва", "city_key": "moscow", "report": report()}

    # Per-client reservations are atomic before provider await.
    first_visitor = await asyncio.gather(*[
        advisor.consult(**kwargs, client_key="synthetic-client-a", user_question=f"Safe generic question {i}")
        for i in range(10)
    ])
    assert len(captured) == 2
    assert sum(result["model"] == advisor.model for result in first_visitor) == 2
    assert all(result["remaining_daily"] == 0 for result in first_visitor)

    # A different visitor can use the remaining global allowance.
    first_generic = await advisor.consult(**kwargs, client_key="synthetic-client-b")
    assert first_generic["model"] == advisor.model
    assert first_generic["remaining_daily"] == 1
    assert not first_generic["cached"]

    # Generic cached answers remain free, including when a visitor is exhausted.
    cached_b = await advisor.consult(**kwargs, client_key="synthetic-client-b")
    cached_a = await advisor.consult(**kwargs, client_key="synthetic-client-a")
    assert cached_b["cached"] and cached_b["remaining_daily"] == 1
    assert cached_a["cached"] and cached_a["remaining_daily"] == 0
    assert len(captured) == 3

    second_b = await advisor.consult(
        **kwargs, client_key="synthetic-client-b", user_question="New general question",
    )
    assert second_b["model"] == advisor.model
    assert second_b["remaining_daily"] == 0
    # Global quota is still respected, no new visitor can bypass it.
    blocked_c = await advisor.consult(
        **kwargs, client_key="synthetic-client-c", user_question="Question",
    )
    assert blocked_c["model"].endswith("(limit reached)")
    assert blocked_c["remaining_daily"] == 0
    assert len(captured) == 4
    assert len(advisor._cache) == 1  # only generic response
    assert len(advisor._client_requests) == 2  # allocated only on actual attempts
    assert not any("synthetic-client" in repr(payload) for payload in captured)
    assert all("synthetic-client" not in key for key in advisor._client_requests)


async def test_failed_provider_attempts_count_only_against_actual_visitor_and_global(monkeypatch):
    captured = mock_provider(monkeypatch, fail=True)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", daily_limit=4, client_daily_limit=1)
    kwargs = {
        "city_name": "Москва", "city_key": "moscow", "report": report(),
        "user_question": "General question",
    }
    failed = await advisor.consult(**kwargs, client_key="visitor-a")
    blocked = await advisor.consult(**kwargs, client_key="visitor-a")
    other = await advisor.consult(**kwargs, client_key="visitor-b")
    assert failed["model"].endswith("(fallback)")
    assert blocked["model"].endswith("(limit reached)")
    assert other["model"].endswith("(fallback)")
    assert len(captured) == 2
    assert len(advisor._requests) == 2
    assert not advisor._cache


def test_default_client_budget_is_bounded_and_expired_buckets_are_removed(monkeypatch):
    monkeypatch.delenv("AI_PER_CLIENT_DAILY_LIMIT", raising=False)
    advisor = AirTraceAIAdvisor(api_key="", daily_limit=60)
    assert advisor.client_daily_limit == 10
    assert AirTraceAIAdvisor(api_key="", daily_limit=3).client_daily_limit == 3
    assert AirTraceAIAdvisor(api_key="", daily_limit=3, client_daily_limit=20).client_daily_limit == 3
    from collections import deque
    digest = hashlib.sha256(b"synthetic-client").hexdigest()
    advisor._requests.append(100.0)
    advisor._client_requests[digest] = deque([100.0])
    assert advisor._clean_rate_limiter(101.0, digest) == 9
    assert advisor._clean_rate_limiter(86501.0, digest) == 10
    assert not advisor._requests and not advisor._client_requests
