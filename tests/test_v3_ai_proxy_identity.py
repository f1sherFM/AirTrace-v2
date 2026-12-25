"""Offline two-hop SSR/API tests for trusted consultation visitor identity."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
import yaml

from application.web.service import WebAppService
from core import ai_proxy
from core.app_factory import create_api_app
from infrastructure.rate_limiting.rate_limit_middleware import RateLimitMiddleware
from infrastructure.rate_limiting.rate_limiter import RateLimiter
from web import web_app


SECRET = "0123456789abcdef" * 4  # Synthetic fixture, not a configured credential.


def asgi_request(ip, *, headers=None, method="POST", path="/v3/ai/consult", gateway=None):
    return Request({"type": "http", "method": method, "path": path, "scheme": "http",
                    "server": ("api.test", 8000), "client": (ip, 12345),
                    "app": SimpleNamespace(state=SimpleNamespace(airtrace_ai_proxy_gateway=gateway)),
                    "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()]})


def test_signature_scope_and_invalid_header_fallback(monkeypatch):
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", SECRET)
    headers = ai_proxy.consultation_identity_headers("::ffff:198.51.100.4")
    assert headers[ai_proxy.IP_HEADER] == "198.51.100.4"
    request = asgi_request("172.20.0.2", headers=headers)
    assert ai_proxy.verified_visitor_ip(request) == "198.51.100.4"
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=headers, method="GET")) is None
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=headers, path="/v2/alerts")) is None
    spoofed = {**headers, ai_proxy.IP_HEADER: "203.0.113.8"}
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=spoofed)) is None
    direct = ai_proxy.consultation_client_key(asgi_request("172.20.0.2"), [])
    assert ai_proxy.consultation_client_key(asgi_request("172.20.0.2", headers=spoofed), []) == direct
    monkeypatch.setattr(ai_proxy.time, "time", lambda: int(headers[ai_proxy.TIME_HEADER]) + 61)
    assert ai_proxy.verified_visitor_ip(request) is None
    assert ai_proxy.consultation_client_key(request, []) == direct



def test_identity_is_pinned_between_middleware_and_router(monkeypatch):
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", SECRET)
    headers = ai_proxy.consultation_identity_headers("198.51.100.8")
    request = asgi_request("172.20.0.2", headers=headers)
    first = ai_proxy.consultation_client_key(request, [])
    monkeypatch.setattr(ai_proxy.time, "time", lambda: int(headers[ai_proxy.TIME_HEADER]) + 61)
    assert ai_proxy.consultation_client_key(request, []) == first
    new_request = asgi_request("172.20.0.2", headers=headers)
    assert ai_proxy.consultation_client_key(new_request, []) != first

def test_only_independent_strong_proxy_secret_signs_or_verifies(monkeypatch):
    monkeypatch.delenv("AIRTRACE_AI_PROXY_SECRET", raising=False)
    monkeypatch.delenv("ALERTS_API_KEY", raising=False)
    monkeypatch.delenv("ALERTS_API_KEYS", raising=False)
    assert ai_proxy.consultation_identity_headers("203.0.113.1") == {}
    timestamp = str(int(ai_proxy.time.time()))
    def forged(key):
        ip = "203.0.113.1"
        return {ai_proxy.IP_HEADER: ip, ai_proxy.TIME_HEADER: timestamp,
                ai_proxy.SIGNATURE_HEADER: ai_proxy._signature(key.encode(), ip, timestamp)}
    monkeypatch.setenv("ALERTS_API_KEY", SECRET)
    assert ai_proxy.consultation_identity_headers("203.0.113.1") == {}
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=forged(SECRET))) is None
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", f"  {SECRET}  ")  # trim exactly like alert auth
    assert not ai_proxy.has_valid_ai_proxy_secret()
    assert ai_proxy.consultation_identity_headers("203.0.113.1") == {}
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=forged(SECRET))) is None
    rotated = "abcdef0123456789" * 4
    monkeypatch.setenv("ALERTS_API_KEYS", f" another-key, {rotated}, final-key ")
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", rotated)
    assert not ai_proxy.has_valid_ai_proxy_secret()
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=forged(rotated))) is None
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", "weak")
    assert not ai_proxy.has_valid_ai_proxy_secret()
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", "fedcba9876543210" * 4)
    assert ai_proxy.has_valid_ai_proxy_secret()
    signed = ai_proxy.consultation_identity_headers("2001:0db8:0:0::a")
    assert signed[ai_proxy.IP_HEADER] == "2001:db8::a"
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=signed)) == "2001:db8::a"
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=forged(rotated))) is None
    monkeypatch.delenv("AIRTRACE_AI_PROXY_SECRET")
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=signed)) is None


def test_only_explicit_trusted_web_peer_can_forward_address(monkeypatch):
    monkeypatch.setenv("WEB_TRUSTED_PROXY_IPS", "172.20.0.1")
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "true")
    def unexpected_read():
        raise AssertionError("Gateway must not be discovered on request path")
    monkeypatch.setattr(ai_proxy, "_docker_bridge_gateway", unexpected_read)
    headers = {"X-Forwarded-For": "203.0.113.9, 198.51.100.3", "X-Real-IP": "203.0.113.10",
               ai_proxy.IP_HEADER: "203.0.113.11"}
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.1", headers=headers)) == "198.51.100.3"
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "172.20.0.99"
    assert ai_proxy.web_visitor_ip(asgi_request("198.51.100.4", headers=headers)) == "198.51.100.4"
    monkeypatch.setenv("WEB_TRUSTED_PROXY_IPS", "0.0.0.0/0,::/0,*")
    assert ai_proxy.web_visitor_ip(asgi_request("198.51.100.4", headers=headers)) == "198.51.100.4"
    monkeypatch.delenv("WEB_TRUSTED_PROXY_IPS")
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "172.20.0.99"
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers, gateway="172.20.0.99")) == "198.51.100.3"
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "false")
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "172.20.0.99"


def test_bridge_gateway_is_exact_and_ambiguous_routes_fail_closed(monkeypatch):
    fixture = "Iface Destination Gateway Flags RefCnt Use Metric Mask\neth0 00000000 010014AC 0003 0 0 0 00000000\neth0 000014AC 00000000 0001 0 0 0 0000FFFF\n"
    read = SimpleNamespace(read_text=lambda **kwargs: fixture)
    monkeypatch.setattr(ai_proxy, "Path", lambda path: read)
    assert ai_proxy._docker_bridge_gateway() == "172.20.0.1"
    fixture += "eth1 00000000 010015AC 0003 0 0 0 00000000\n"
    assert ai_proxy._docker_bridge_gateway() is None
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "true")
    monkeypatch.delenv("WEB_TRUSTED_PROXY_IPS", raising=False)
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.1", headers={"X-Forwarded-For": "203.0.113.5"})) == "172.20.0.1"
    fixture = "malformed\neth0 00000000 not-a-gateway 0003\n"
    assert ai_proxy._docker_bridge_gateway() is None


@pytest.mark.asyncio
async def test_real_ssr_get_post_separate_visitors_and_reject_spoofing(monkeypatch):
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", SECRET)
    monkeypatch.setenv("WEB_TRUSTED_PROXY_IPS", "172.20.0.1")
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "false")
    monkeypatch.setenv("AI_API_TRUSTED_PROXY_IPS", "172.20.0.1")
    backend = create_api_app()
    limiter = RateLimiter()
    limiter._redis_enabled = False
    backend.add_middleware(RateLimitMiddleware, rate_limiter=limiter, max_requests_per_ip_per_minute=1)
    result = {"city_key": "moscow", "city_name": "Москва", "verdict": "local fixture", "model": "mock",
              "cached": False, "remaining_daily": 10, "generated_at": "fixture"}
    query = AsyncMock(return_value=result)
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", query)
    service = WebAppService(alerts_api_base_url="http://api.test", alerts_transport=httpx.ASGITransport(app=backend, client=("172.20.0.2", 10001)))
    monkeypatch.setattr(web_app, "air_service", service)
    # Host reverse proxy rewrites XFF; two actual visitors share the physical SSR connection.
    web_transport = httpx.ASGITransport(app=web_app.app, client=("172.20.0.1", 10002))
    async with httpx.AsyncClient(transport=web_transport, base_url="http://web.test") as client:
        one = await client.post("/v3/ai/consult", json={"city_key": "moscow"}, headers={"X-Forwarded-For": "198.51.100.1"})
        blocked = await client.get("/v3/ai/consult/", headers={"X-Forwarded-For": "198.51.100.1"})
        two = await client.get("/v3/ai/consult", headers={"X-Forwarded-For": "203.0.113.111, 2001:db8::2"})
    assert (one.status_code, blocked.status_code, two.status_code) == (200, 429, 200)
    assert blocked.headers["Cache-Control"] == "no-store"
    assert query.await_count == 2
    assert all(call.kwargs["allow_remote"] is True for call in query.await_args_list)
    keys = [item.kwargs["client_key"] for item in query.await_args_list]
    assert len(set(keys)) == 2
    assert all(len(key) == 64 for key in keys)
    # An untrusted external client cannot make its own quota look like a different visitor.
    transport = httpx.ASGITransport(app=web_app.app, client=("198.51.100.1", 10003))
    async with httpx.AsyncClient(transport=transport, base_url="http://web.test") as client:
        spoofed = await client.post("/v3/ai/consult/", json={"city_key": "moscow"}, headers={"X-Forwarded-For": "203.0.113.200", ai_proxy.IP_HEADER: "203.0.113.200", ai_proxy.SIGNATURE_HEADER: "0" * 64})
    assert spoofed.status_code == 429
    assert query.await_count == 2
    # The same visitor behind the trusted public API edge uses the same bucket as SSR.
    edge_transport = httpx.ASGITransport(app=backend, client=("172.20.0.1", 10005))
    async with httpx.AsyncClient(transport=edge_transport, base_url="http://api.test") as client:
        same_visitor = await client.get("/v3/ai/consult", headers={"X-Forwarded-For": "203.0.113.222, 2001:db8::2"})
    assert same_visitor.status_code == 429
    assert query.await_count == 2
    # Direct API traffic has its own validated peer identity. A bogus signature cannot alter it.
    direct_transport = httpx.ASGITransport(app=backend, client=("198.51.100.77", 10004))
    async with httpx.AsyncClient(transport=direct_transport, base_url="http://api.test") as client:
        direct = await client.get("/v3/ai/consult")
        bad = await client.post("/v3/ai/consult", json={"city_key": "moscow"}, headers={**ai_proxy.consultation_identity_headers("203.0.113.1"), ai_proxy.SIGNATURE_HEADER: "0" * 64, "X-Forwarded-For": "203.0.113.2"})
    assert (direct.status_code, bad.status_code) == (200, 429)
    assert query.await_count == 3
    assert query.await_args.kwargs["client_key"] not in keys


@pytest.mark.parametrize("path", ["/v3/ai/consult", "/v3/ai/consult/"])
def test_unhandled_consultation_failure_is_private_and_never_cacheable(monkeypatch, path):
    marker = "PRIVATE_SYNTHETIC_QUESTION_SENTINEL"
    query = AsyncMock(side_effect=RuntimeError(marker))
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", query)
    client = TestClient(create_api_app(), raise_server_exceptions=False)
    response = client.post(path, json={"city_key": "moscow", "question": marker})
    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-AirTrace-API-Version"] == "3"
    assert marker not in response.text
    monkeypatch.setattr(web_app.air_service, "get_ai_consultation", query)
    web_client = TestClient(web_app.app, raise_server_exceptions=False)
    response = web_client.post(path, json={"city_key": "moscow", "question": marker})
    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    assert marker not in response.text


def test_compose_explicitly_configures_gateway_and_shared_identity():
    services = yaml.safe_load(Path("docker-compose.prod.yml").read_text())["services"]
    api, web = services["api"], services["web"]
    assert api["ports"] == ["127.0.0.1:8000:8000"]
    assert web["ports"] == ["127.0.0.1:3000:3000"]
    assert "--no-proxy-headers" in api["command"] and "--no-proxy-headers" in web["command"]
    assert api["environment"]["AIRTRACE_AI_PROXY_SECRET"] == web["environment"]["AIRTRACE_AI_PROXY_SECRET"]
    assert api["environment"]["ALERTS_API_KEY"] == web["environment"]["ALERTS_API_KEY"]
    assert web["environment"]["WEB_TRUST_PROXY_DOCKER_GATEWAY"] == "${WEB_TRUST_PROXY_DOCKER_GATEWAY:-true}"
    assert "AI_PER_CLIENT_DAILY_LIMIT" not in web["environment"]
    assert api["environment"]["AI_REQUIRE_PROXY_SECRET"] == "${AI_REQUIRE_PROXY_SECRET:-true}"
    assert "AI_REQUIRE_PROXY_SECRET" not in web["environment"]
    assert api["environment"]["AI_API_TRUST_PROXY_DOCKER_GATEWAY"] == "${AI_API_TRUST_PROXY_DOCKER_GATEWAY:-true}"


@pytest.mark.asyncio
@pytest.mark.parametrize("dedicated", [None, "weak", SECRET])
async def test_unsigned_or_equal_secret_ssr_is_deterministic_only(monkeypatch, dedicated):
    monkeypatch.setenv("ALERTS_API_KEY", SECRET)
    monkeypatch.delenv("ALERTS_API_KEYS", raising=False)
    if dedicated is None:
        monkeypatch.delenv("AIRTRACE_AI_PROXY_SECRET", raising=False)
    else:
        monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", dedicated)
    result = {"city_key": "moscow", "city_name": "Москва", "verdict": "local fixture", "model": "mock",
              "cached": False, "remaining_daily": 10, "generated_at": "fixture"}
    query = AsyncMock(return_value=result)
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", query)
    backend = create_api_app()
    service = WebAppService(alerts_api_base_url="http://api.test", alerts_transport=httpx.ASGITransport(app=backend, client=("172.20.0.2", 10001)))
    monkeypatch.setattr(web_app, "air_service", service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app.app, client=("198.51.100.2", 10002)), base_url="http://web.test") as client:
        response = await client.post("/v3/ai/consult", json={"city_key": "moscow"})
        second = await client.get("/v3/ai/consult")
    assert (response.status_code, second.status_code) == (200, 200)
    assert query.await_count == 2
    assert all(call.kwargs["allow_remote"] is False for call in query.await_args_list)
    # The marker is only a deny signal: a direct public API caller (when
    # standalone) remains eligible, but cannot elevate a forged marked hop.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=backend, client=("198.51.100.2", 10003)), base_url="http://api.test") as client:
        direct = await client.get("/v3/ai/consult")
        assert direct.status_code == 200 and query.await_args.kwargs["allow_remote"] is True
        malicious = await client.post("/v3/ai/consult", json={"city_key": "moscow"}, headers={ai_proxy.SSR_PROXY_HEADER: "1", ai_proxy.IP_HEADER: "203.0.113.4", ai_proxy.SIGNATURE_HEADER: "0" * 64})
        assert malicious.status_code == 200 and query.await_args.kwargs["allow_remote"] is False


@pytest.mark.asyncio
async def test_real_app_lifespans_prime_gateway_off_event_loop_and_never_read_on_requests(monkeypatch):
    from core import app_factory
    from config import config
    from infrastructure.integrations.open_meteo_weather import open_meteo_weather_service

    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", "abcdef0123456789" * 4)
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "true")
    monkeypatch.setenv("AI_API_TRUST_PROXY_DOCKER_GATEWAY", "true")
    monkeypatch.delenv("WEB_TRUSTED_PROXY_IPS", raising=False)
    monkeypatch.delenv("AI_API_TRUSTED_PROXY_IPS", raising=False)
    monkeypatch.delenv("RATE_LIMIT_TRUSTED_PROXIES", raising=False)
    monkeypatch.setattr(config.performance, "rate_limit_trust_forwarded_headers", None)
    monkeypatch.setattr(config.performance, "rate_limit_trusted_proxy_ips", None)
    monkeypatch.setattr(config.performance, "rate_limiting_enabled", False)
    monkeypatch.setattr(config.performance, "connection_pooling_enabled", False)
    monkeypatch.setattr(config.alert_evaluation, "enabled", False)
    monkeypatch.setenv("HISTORY_INGEST_RUN_ON_STARTUP", "false")
    # Keep real lifecycle control, but do not modify any existing service
    # clients, persistent database or background health/provider tasks.
    monkeypatch.setattr(app_factory.unified_weather_service, "cleanup", AsyncMock())
    monkeypatch.setattr(open_meteo_weather_service, "close", AsyncMock())
    monkeypatch.setattr(app_factory, "close_database_runtime", AsyncMock())
    monkeypatch.setattr(app_factory, "get_graceful_degradation_manager", lambda: SimpleNamespace(register_component=AsyncMock(), cleanup=AsyncMock()))
    monkeypatch.setattr(app_factory, "AirQualityService", lambda: SimpleNamespace(cleanup=AsyncMock()))
    discovered = []
    def read_gateway():
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            discovered.append(True)
        else:
            raise AssertionError("Gateway file read must not run on the event loop")
        return "172.20.0.1"
    monkeypatch.setattr(ai_proxy, "_docker_bridge_gateway", read_gateway)
    backend = create_api_app()
    result = {"city_key": "moscow", "city_name": "Москва", "verdict": "local fixture", "model": "mock",
              "cached": False, "remaining_daily": 10, "generated_at": "fixture"}
    query = AsyncMock(return_value=result)
    monkeypatch.setattr("application.queries.ai_consult.get_ai_consultation", query)
    service = WebAppService(alerts_api_base_url="http://api.test", alerts_transport=httpx.ASGITransport(app=backend, client=("172.20.0.2", 12345)))
    monkeypatch.setattr(web_app, "air_service", service)
    async with backend.router.lifespan_context(backend):
        async with web_app.app.router.lifespan_context(web_app.app):
            assert discovered == [True, True]
            assert backend.state.airtrace_ai_proxy_gateway == web_app.app.state.airtrace_ai_proxy_gateway == "172.20.0.1"
            def unexpected_read():
                raise AssertionError("No gateway discovery during requests")
            monkeypatch.setattr(ai_proxy, "_docker_bridge_gateway", unexpected_read)
            headers = {"X-Forwarded-For": "198.51.100.9"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app.app, client=("172.20.0.1", 12345)), base_url="http://web.test") as client:
                assert (await client.get("/v3/ai/consult", headers=headers)).status_code == 200
                web_key = query.await_args.kwargs["client_key"]
                assert query.await_args.kwargs["allow_remote"] is True
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=backend, client=("172.20.0.1", 12345)), base_url="http://api.test") as client:
                assert (await client.get("/v3/ai/consult", headers=headers)).status_code == 200
                assert query.await_args.kwargs["client_key"] == web_key
    web_app.app.state.airtrace_ai_proxy_gateway = None
