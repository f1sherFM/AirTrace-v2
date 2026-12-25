"""Authenticated visitor identity for the private SSR -> API consultation hop."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Iterable

from starlette.requests import Request

from core.privacy import is_ai_consult_path
from core.env import configured_alert_api_keys

IP_HEADER = "X-AirTrace-Visitor-IP"
TIME_HEADER = "X-AirTrace-Visitor-Time"
SIGNATURE_HEADER = "X-AirTrace-Visitor-Signature"
SSR_PROXY_HEADER = "X-AirTrace-SSR-Proxy"
_MAX_SIGNATURE_AGE_SECONDS = 60
_HASH_KEY = secrets.token_bytes(32)


def _signing_key() -> bytes | None:
    # Alert credentials are held by alert API clients, not just internal SSR.
    # Never derive trust from those credentials or accept an equal value.
    raw = os.getenv("AIRTRACE_AI_PROXY_SECRET", "").strip()
    if len(raw) < 32 or len(set(raw)) < 8:
        return None
    key = raw.encode("utf-8")
    if any(hmac.compare_digest(key, alert_key.encode("utf-8")) for alert_key in configured_alert_api_keys()):
        return None
    return key


def has_valid_ai_proxy_secret() -> bool:
    return _signing_key() is not None


def proxy_secret_required() -> bool:
    # Standalone defaults to no requirement; any nonempty invalid setting is
    # treated as required, rather than silently permitting external requests.
    raw = os.getenv("AI_REQUIRE_PROXY_SECRET", "").strip().lower()
    return bool(raw) and raw not in {"0", "false", "no", "off"}


def normalize_ip(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 64 or "%" in value:
        return None
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


def parse_proxy_networks(entries: Iterable[str]) -> list:
    networks = []
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry.strip(), strict=False)
        except ValueError:
            continue
        # A wildcard trust rule must never turn arbitrary browser XFF into identity.
        if network.prefixlen:
            networks.append(network)
    return networks


def _is_trusted(ip: str, networks: Iterable) -> bool:
    address = ipaddress.ip_address(ip)
    return any(network.prefixlen and address in network for network in networks)


def _trusted_client_ip(request: Request, networks: Iterable) -> str | None:
    peer = normalize_ip(request.client.host if request.client else None)
    if peer is None or not _is_trusted(peer, networks):
        return peer
    # Walk from the trusted direct proxy to the first untrusted hop. Never use
    # the leftmost browser-controlled prefix, X-Real-IP, or custom headers.
    forwarded = request.headers.get("X-Forwarded-For", "")
    if len(forwarded) > 2048:
        return peer
    for raw_hop in reversed(forwarded.split(",")):
        hop = normalize_ip(raw_hop)
        if hop is None:
            return peer
        if not _is_trusted(hop, networks):
            return hop
    return peer


def _docker_bridge_gateway() -> str | None:
    """Find one active IPv4 default gateway, not an entire Docker subnet."""
    try:
        lines = Path("/proc/net/route").read_text(encoding="ascii").splitlines()[1:]
        gateways = set()
        for line in lines:
            columns = line.split()
            if len(columns) < 4 or columns[1] != "00000000" or (int(columns[3], 16) & 3) != 3:
                continue
            gateway = int(columns[2], 16)
            if gateway:
                gateways.add(str(ipaddress.IPv4Address(gateway.to_bytes(4, "little"))))
        return next(iter(gateways)) if len(gateways) == 1 else None
    except (OSError, ValueError, UnicodeError, OverflowError):
        return None


async def prime_ai_proxy_gateway(app: Any, *, role: str) -> None:
    """Resolve the optional gateway once at lifespan startup, off the event loop."""
    if role == "web":
        declared = os.getenv("WEB_TRUSTED_PROXY_IPS", "").strip()
        enabled = os.getenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "false").lower() == "true"
    elif role == "api":
        declared = os.getenv("AI_API_TRUSTED_PROXY_IPS", "").strip()
        enabled = os.getenv("AI_API_TRUST_PROXY_DOCKER_GATEWAY", "false").lower() == "true"
    else:
        raise ValueError("Unknown AI proxy role")
    app.state.airtrace_ai_proxy_gateway = (
        await asyncio.to_thread(_docker_bridge_gateway) if enabled and not declared else None
    )


def _startup_gateway(request: Request) -> str | None:
    # No request-time filesystem IO, including when a lifespan was not run.
    app = request.scope.get("app")
    state = getattr(app, "state", None)
    return getattr(state, "airtrace_ai_proxy_gateway", None)


def web_visitor_ip(request: Request) -> str | None:
    declared = os.getenv("WEB_TRUSTED_PROXY_IPS", "").strip()
    if declared:
        networks = parse_proxy_networks(declared.split(","))
    elif os.getenv("WEB_TRUST_PROXY_DOCKER_GATEWAY", "false").lower() == "true":
        gateway = _startup_gateway(request)
        networks = parse_proxy_networks([gateway]) if gateway else []
    else:
        networks = []
    return _trusted_client_ip(request, networks)


def _signature(key: bytes, ip: str, timestamp: str) -> str:
    message = f"airtrace:internal-ai-visitor:v1\nPOST\n/v3/ai/consult\n{ip}\n{timestamp}".encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def consultation_identity_headers(visitor_ip: str | None) -> dict[str, str]:
    key = _signing_key()
    ip = normalize_ip(visitor_ip)
    if key is None or ip is None:
        return {}
    timestamp = str(int(time.time()))
    return {IP_HEADER: ip, TIME_HEADER: timestamp, SIGNATURE_HEADER: _signature(key, ip, timestamp)}


def verified_visitor_ip(request: Request) -> str | None:
    # SSR always sends consultation requests as POST to the canonical API route.
    # Neither a public GET nor any other endpoint can consume this identity.
    if request.method != "POST" or not is_ai_consult_path(request.url.path):
        return None
    key = _signing_key()
    raw_ip = request.headers.get(IP_HEADER)
    ip = normalize_ip(raw_ip)
    timestamp = request.headers.get(TIME_HEADER, "")
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if (key is None or ip is None or raw_ip != ip or
            not re.fullmatch(r"[0-9]{10,12}", timestamp) or
            not re.fullmatch(r"[0-9a-f]{64}", signature)):
        return None
    age = time.time() - int(timestamp)
    if not -5 <= age <= _MAX_SIGNATURE_AGE_SECONDS:
        return None
    if not hmac.compare_digest(_signature(key, ip, timestamp), signature):
        return None
    return ip


def _api_proxy_networks(request: Request, configured: Iterable | None = None) -> list:
    from config import config
    # The direct API can also be exposed through the trusted host reverse proxy.
    # These narrowly scoped options affect AI visitor counting only.
    declared = os.getenv("AI_API_TRUSTED_PROXY_IPS", "").strip()
    if declared:
        return parse_proxy_networks(declared.split(","))
    performance = config.performance
    if performance.rate_limit_trust_forwarded_headers is False:
        return []
    if configured:
        return list(configured)
    entries = performance.rate_limit_trusted_proxy_ips
    if entries is not None:
        return parse_proxy_networks(entries)
    legacy = os.getenv("RATE_LIMIT_TRUSTED_PROXIES", "").strip()
    if legacy:
        return parse_proxy_networks(legacy.split(","))
    if os.getenv("AI_API_TRUST_PROXY_DOCKER_GATEWAY", "false").lower() == "true":
        gateway = _startup_gateway(request)
        return parse_proxy_networks([gateway]) if gateway else []
    return []


def consultation_client_key(request: Request, networks: Iterable | None = None) -> str:
    # Pin identity once across the middleware and route. A signature valid at
    # entry must not expire while a Redis limiter or another middleware awaits.
    cached = getattr(request.state, "airtrace_ai_client_key", None)
    if cached is not None:
        return cached
    ip = verified_visitor_ip(request)
    request.state.airtrace_ai_identity_verified = ip is not None
    if ip is None:
        ip = _trusted_client_ip(request, _api_proxy_networks(request, networks))
    # Persistent raw visitor IPs never enter the AI rate buckets. A process
    # random key is used only if a deployment has no suitable shared secret.
    key = _signing_key() or _HASH_KEY
    bucket = hmac.new(key, f"airtrace:ai-rate-bucket:v1\n{ip or 'unknown'}".encode("ascii"), hashlib.sha256).hexdigest()
    request.state.airtrace_ai_client_key = bucket
    return bucket


def consultation_remote_allowed(request: Request) -> bool:
    """An unsigned SSR hop is local-only; the marker can never grant trust."""
    if SSR_PROXY_HEADER not in request.headers:
        return True
    consultation_client_key(request)
    return bool(request.state.airtrace_ai_identity_verified)
