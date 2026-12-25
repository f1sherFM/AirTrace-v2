"""Shared helpers for paths carrying private consultation inputs."""


def is_ai_consult_path(path: str) -> bool:
    """Recognize the canonical consultation path and its trailing-slash aliases."""
    return path.rstrip("/") == "/v3/ai/consult"
