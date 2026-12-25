"""Exercise real Uvicorn HTTP protocol logging without opening network sockets."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from uvicorn import Config
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol
from uvicorn.server import ServerState

from core.access_logging import QuerylessAccessFilter, configure_access_log_privacy


_ROOT = Path(__file__).resolve().parents[1]
_PRIVATE_MARKER = "SYNTHETIC_PRIVATE_QUESTION_DO_NOT_LOG"


class _AccessCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture(params=["main.py", "web/web_app.py"])
def bootstrap(request, monkeypatch):
    # conftest already imports main. Clear filters and load each actual app entry
    # point in isolation to prove neither process depends on the other's setup.
    logger = logging.getLogger("uvicorn.access")
    previous_level = logger.level
    capture = _AccessCapture()
    monkeypatch.setattr(logger, "filters", [])
    monkeypatch.setattr(logger, "handlers", [capture])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "disabled", False)
    logger.setLevel(logging.INFO)
    try:
        spec = importlib.util.spec_from_file_location("_access_log_test_app", _ROOT / request.param)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert any(isinstance(item, QuerylessAccessFilter) for item in logger.filters)
        configure_access_log_privacy()
        assert sum(isinstance(item, QuerylessAccessFilter) for item in logger.filters) == 1
        yield module.app, capture
    finally:
        logger.setLevel(previous_level)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol_type, protocol_name", [(H11Protocol, "h11"), (HttpToolsProtocol, "httptools")])
async def test_uvicorn_access_log_omits_query_for_api_and_web(bootstrap, protocol_type, protocol_name):
    app, capture = bootstrap
    config = Config(app, http=protocol_name, ws="none", lifespan="off", log_config=None, proxy_headers=False)
    config.load()
    for path in ("/v3/ai/consult", "/v3/ai/consult/", "/v3/ai/%63onsult", "/not-an-endpoint"):
        state = ServerState()
        protocol = protocol_type(config=config, server_state=state, app_state={})
        transport = MagicMock(spec=asyncio.Transport)
        transport.get_extra_info.side_effect = lambda name, *args: {
            "peername": ("127.0.0.1", 12345), "sockname": ("127.0.0.1", 8000),
        }.get(name)
        transport.is_closing.return_value = False
        protocol.connection_made(transport)
        try:
            # Drive the actual request parser and response cycle, not a manually
            # constructed log tuple. Legacy GET questions must not be logged even
            # on denied, redirected, encoded, or unmatched endpoints.
            protocol.data_received(
                f"GET {path}?%71={_PRIVATE_MARKER}&lat=55.7558 HTTP/1.1\r\n"
                "Host: localhost\r\nConnection: close\r\n\r\n".encode("ascii")
            )
            await asyncio.wait_for(asyncio.gather(*state.tasks), timeout=2)
        finally:
            protocol.connection_lost(None)
    assert len(capture.records) == 4
    for record in capture.records:
        address, method, logged_path, version, status = record.args
        assert address == "127.0.0.1:12345"
        assert method == "GET" and version == "1.1"
        assert isinstance(status, int) and status >= 300
        assert logged_path.startswith("/") and "?" not in logged_path
        assert _PRIVATE_MARKER not in record.getMessage()
        assert "55.7558" not in record.getMessage()
    assert capture.records[0].args[2] == "/v3/ai/consult"
    assert capture.records[0].args[4] == 400


def test_access_filter_fails_closed_for_unexpected_record_formats():
    filter_ = QuerylessAccessFilter()
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                               f"GET /v3/ai/consult?q={_PRIVATE_MARKER}", (), None)
    assert filter_.filter(record) is False
