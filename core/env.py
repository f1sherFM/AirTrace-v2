"""Minimal repository-local .env loader."""

from __future__ import annotations

import os
from pathlib import Path


def load_repo_env(*, root_dir: str | Path, override: bool = False) -> Path | None:
    env_path = Path(root_dir) / ".env"
    if not env_path.exists():
        return None

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]

        if override or key not in os.environ:
            os.environ[key] = value

    return env_path


def configured_alert_api_keys() -> list[str]:
    """Resolve all accepted alert-delivery credentials, including rotation keys."""
    keys: list[str] = []
    for raw in [os.getenv("ALERTS_API_KEY", ""), *os.getenv("ALERTS_API_KEYS", "").split(",")]:
        candidate = raw.strip()
        if candidate and candidate not in keys:
            keys.append(candidate)
    return keys
