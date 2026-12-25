"""Offline regression tests for AI advice, provider quota, cache and API contract."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from core.settings import get_cities_mapping
from domain.cardio import analyze_city_cardio
from infrastructure.ai import AirTraceAIAdvisor
from main import app
from web.web_app import app as web_app
from tests.v3_ssr_fixtures import stub_v3_ssr_telemetry  # noqa: F401

client = TestClient(app)
web_client = TestClient(web_app)


def _report(city_key="moscow", *, aqi=20, temp=10.0, apparent_temp=10.0):
    city = get_cities_mapping()[city_key]
    return analyze_city_cardio(
        city_key=city_key, city_name=city["name"], region=city.get("region"),
        current_aqi=aqi, pollutants={"pm2_5": 5.0},
        weather_data={
            "temperature": temp, "apparent_temperature": apparent_temp,
            "precipitation": 0.0, "weather_code": 0, "wind_speed": 5.0,
        },
        hourly_forecast=[],
    )


@pytest.fixture
def offline_advisor(monkeypatch):
    async def report(city_key):
        return _report(city_key)

    advisor = AirTraceAIAdvisor(api_key="")
    monkeypatch.setattr("application.queries.ai_consult.ai_advisor", advisor)
    monkeypatch.setattr("application.queries.ai_consult.get_city_cardio_analysis", report)
    return advisor


def test_ai_consult_post_endpoint(offline_advisor):
    response = client.post("/v3/ai/consult", json={"city_key": "novosibirsk"})
    assert response.status_code == 200
    data = response.json()
    assert data["city_key"] == "novosibirsk"
    assert data["city_name"] == "Новосибирск"
    assert len(data["verdict"]) > 20
    assert set(("model", "cached", "remaining_daily")) <= data.keys()
    assert "no-store" in response.headers["cache-control"]


def test_ai_consult_get_endpoint(offline_advisor):
    response = client.get("/v3/ai/consult?city=moscow")
    assert response.status_code == 200
    data = response.json()
    assert data["city_key"] == "moscow"
    assert "verdict" in data
    assert "no-store" in response.headers["cache-control"]


def test_ai_consult_generic_cache_and_private_question(offline_advisor):
    req = {"city_key": "spb"}
    r1 = client.post("/v3/ai/consult", json=req)
    assert r1.status_code == 200
    assert r1.json()["cached"] is False
    r2 = client.post("/v3/ai/consult", json=req)
    assert r2.status_code == 200
    assert r2.json()["cached"] is True

    req["question"] = "Synthetic private text (do not cache)"
    for _ in range(2):
        response = client.post("/v3/ai/consult", json=req)
        assert response.status_code == 200
        assert response.json()["cached"] is False
        assert req["question"] not in response.json()["verdict"]
    assert len(offline_advisor._cache) == 1


def test_ai_missing_city_and_question_limits(offline_advisor):
    assert client.post("/v3/ai/consult", json={"city_key": "unknown_city"}).status_code == 404
    assert client.get("/v3/ai/consult?city=unknown_city").status_code == 404
    assert client.post("/v3/ai/consult", json={"city_key": "spb", "question": "x"*1001}).status_code == 422
    assert client.get("/v3/ai/consult?city=spb&q=private").status_code in {400, 422}


def _mock_provider(monkeypatch, *, fail=False, finish_reason="stop"):
    calls = []

    async def post(self, url, *, headers, json):
        calls.append(json)
        await asyncio.sleep(0)
        if fail:
            raise httpx.ReadTimeout("synthetic provider read timeout")
        return httpx.Response(
            200, request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "Synthetic informational response"}, "finish_reason": finish_reason}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls


async def test_quota_reserved_before_await_even_on_provider_failure(monkeypatch):
    calls = _mock_provider(monkeypatch, fail=True)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", daily_limit=2)
    report = _report()
    results = await asyncio.gather(*[
        advisor.consult(city_name="Москва", city_key="moscow", report=report, force_refresh=True)
        for _ in range(10)
    ])
    assert len(calls) == 2
    assert all(res["remaining_daily"] == 0 for res in results)


async def test_cache_depends_on_telemetry_and_severe_conditions_bypass_remote(monkeypatch):
    calls = _mock_provider(monkeypatch)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", daily_limit=3)
    report = _report()
    kwargs = {"city_name": "Москва", "city_key": "moscow"}
    first = await advisor.consult(**kwargs, report=report)
    second = await advisor.consult(**kwargs, report=report)
    assert first["model"] == advisor.model
    assert second["cached"] is True
    assert "не медицинское заключение" in first["verdict"]
    severe = _report(aqi=200)
    latest = await advisor.consult(**kwargs, report=severe, user_question="unsafe question")
    assert latest["cached"] is False
    assert latest["model"].startswith("airtrace-expert-rules")
    assert len(calls) == 1
    assert "не передавался внешней модели" in latest["verdict"]
    assert "Отложите уличную пробежку" in latest["verdict"]
    assert "подходящее время не определено" in latest["verdict"]


async def test_explicit_blank_key_never_loads_ambient_secret(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-should-not-be-used")
    calls = _mock_provider(monkeypatch)
    advisor = AirTraceAIAdvisor(api_key="")
    report = _report()
    res = await advisor.consult(city_name="Москва", city_key="moscow", report=report)
    assert res["model"].startswith("airtrace-expert-rules")
    assert not calls


async def test_incomplete_provider_response_is_not_mislabeled_or_cached(monkeypatch):
    _mock_provider(monkeypatch, finish_reason="length")
    advisor = AirTraceAIAdvisor(api_key="synthetic-key")
    report = _report()
    response = await advisor.consult(city_name="Москва", city_key="moscow", report=report)
    assert response["model"] == "airtrace-expert-rules (incomplete response)"
    assert not advisor._cache


def test_deterministic_fallback():
    advisor = AirTraceAIAdvisor(api_key="")
    report = _report("yakutsk", temp=-28.0, apparent_temp=-33.0)
    fallback = advisor._generate_deterministic_analysis("Якутск", report)
    assert "Воздух и лёгкие" in fallback
    assert "Вердикт для активности" in fallback
    assert "Экстремальный мороз" in fallback or "Якутск" in fallback


def test_running_page_has_ai_widget(stub_v3_ssr_telemetry):
    response = web_client.get("/running/novosibirsk")
    assert response.status_code == 200
    assert "ai-advisor-container" in response.text
    assert "AirTrace AI Консультант" in response.text


def test_city_page_has_ai_widget(stub_v3_ssr_telemetry):
    response = web_client.get("/city/moscow")
    assert response.status_code == 200
    assert "ai-advisor-container" in response.text
    assert "AirTrace AI Консультант" in response.text


async def test_missing_particulate_measurement_never_calls_ai(monkeypatch):
    calls = _mock_provider(monkeypatch)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key")
    report = _report().model_copy(update={"pm25_available": False})
    response = await advisor.consult(city_name="Москва", city_key="moscow", report=report)
    assert not calls
    assert response["model"].startswith("airtrace-expert-rules")


@pytest.mark.parametrize("fail,finish_reason", [(True, "stop"), (False, "length")])
async def test_attempted_private_question_fallback_does_not_claim_not_sent(monkeypatch, fail, finish_reason):
    calls = _mock_provider(monkeypatch, fail=fail, finish_reason=finish_reason)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", daily_limit=5)
    question = "Synthetic private text"
    response = await advisor.consult(
        city_name="Москва", city_key="moscow", report=_report(), user_question=question,
    )
    assert len(calls) == 1
    assert "мог быть получен и обработан провайдером" in response["verdict"]
    assert "ответ не использован" in response["verdict"]
    assert "не передавался" not in response["verdict"]
    assert question not in response["verdict"]
    assert not response["cached"] and not advisor._cache


@pytest.mark.parametrize("base_url", [
    "http://provider.invalid/v1", "ftp://provider.invalid", "//provider.invalid",
    "https:///v1", "https://name:secret@provider.invalid/v1",
    "https://provider.invalid/v1?redirect=elsewhere", "https://provider.invalid/v1#fragment",
    "",
])
async def test_insecure_or_ambiguous_provider_url_never_transmits(monkeypatch, base_url):
    calls = _mock_provider(monkeypatch)
    advisor = AirTraceAIAdvisor(api_key="synthetic-key", base_url=base_url, daily_limit=5)
    response = await advisor.consult(
        city_name="Москва", city_key="moscow", report=_report(), user_question="Synthetic private text",
    )
    assert not calls
    assert response["remaining_daily"] == 5
    assert "invalid provider configuration" in response["model"]
    assert "HTTPS-адрес" in response["verdict"]
    assert "не передавался внешней модели" in response["verdict"]
    assert "Synthetic private text" not in response["verdict"]
