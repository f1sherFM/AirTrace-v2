"""Offline two-hop SSR/API tests for trusted consultation visitor identity."""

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


def asgi_request(ip, *, headers=None, method="POST", path="/v3/ai/consult"):
    return Request({"type": "http", "method": method, "path": path, "scheme": "http",
                    "server": ("api.test", 8000), "client": (ip, 12345),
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

def test_missing_or_weak_key_is_safe_and_strong_existing_private_key_works(monkeypatch):
    monkeypatch.delenv("AIRTRACE_AI_PROXY_SECRET", raising=False)
    monkeypatch.delenv("ALERTS_API_KEY", raising=False)
    assert ai_proxy.consultation_identity_headers("203.0.113.1") == {}
    monkeypatch.setenv("ALERTS_API_KEY", "change-me")
    assert ai_proxy.consultation_identity_headers("203.0.113.1") == {}
    monkeypatch.setenv("ALERTS_API_KEY", SECRET)
    signed = ai_proxy.consultation_identity_headers("2001:0db8:0:0::a")
    assert signed[ai_proxy.IP_HEADER] == "2001:db8::a"
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=signed)) == "2001:db8::a"
    monkeypatch.setenv("AIRTRACE_AI_PROXY_SECRET", "weak")
    assert ai_proxy.consultation_identity_headers("2001:db8::a") == {}
    assert ai_proxy.verified_visitor_ip(asgi_request("172.20.0.2", headers=signed)) is None


def test_only_explicit_trusted_web_peer_can_forward_address(monkeypatch):
    monkeypatch.setenv("WEB_TRUSTED_PROXY_IPS", "172.20.0.1")
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "true")
    monkeypatch.setattr(ai_proxy, "_docker_bridge_gateway", lambda: "172.20.0.99")
    headers = {"X-Forwarded-For": "203.0.113.9, 198.51.100.3", "X-Real-IP": "203.0.113.10",
               ai_proxy.IP_HEADER: "203.0.113.11"}
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.1", headers=headers)) == "198.51.100.3"
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "172.20.0.99"
    assert ai_proxy.web_visitor_ip(asgi_request("198.51.100.4", headers=headers)) == "198.51.100.4"
    monkeypatch.setenv("WEB_TRUSTED_PROXY_IPS", "0.0.0.0/0,::/0,*")
    assert ai_proxy.web_visitor_ip(asgi_request("198.51.100.4", headers=headers)) == "198.51.100.4"
    monkeypatch.delenv("WEB_TRUSTED_PROXY_IPS")
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "198.51.100.3"
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "false")
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.99", headers=headers)) == "172.20.0.99"


def test_bridge_gateway_is_exact_and_ambiguous_routes_fail_closed(monkeypatch):
    fixture = "Iface Destination Gateway Flags RefCnt Use Metric Mask\neth0 00000000 010014AC 0003 0 0 0 00000000\neth0 000014AC 00000000 0001 0 0 0 0000FFFF\n"
    read = SimpleNamespace(read_text=lambda **kwargs: fixture)
    monkeypatch.setattr(ai_proxy, "Path", lambda path: read)
    ai_proxy._docker_bridge_gateway.cache_clear()
    assert ai_proxy._docker_bridge_gateway() == "172.20.0.1"
    fixture += "eth1 00000000 010015AC 0003 0 0 0 00000000\n"
    ai_proxy._docker_bridge_gateway.cache_clear()
    assert ai_proxy._docker_bridge_gateway() is None
    monkeypatch.setenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "true")
    monkeypatch.delenv("WEB_TRUSTED_PROXY_IPS", raising=False)
    assert ai_proxy.web_visitor_ip(asgi_request("172.20.0.1", headers={"X-Forwarded-For": "203.0.113.5"})) == "172.20.0.1"
    fixture = "malformed\neth0 00000000 not-a-gateway 0003\n"
    ai_proxy._docker_bridge_gateway.cache_clear()
    assert ai_proxy._docker_bridge_gateway() is None
    ai_proxy._docker_bridge_gateway.cache_clear()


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
    assert api["environment"]["AI_API_TRUST_PROXY_DOCKER_GATEWAY"] == "${AI_API_TRUST_PROXY_DOCKER_GATEWAY:-true}"
