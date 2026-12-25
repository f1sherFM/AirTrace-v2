"""Privacy boundary for Uvicorn's standard HTTP request access records."""

from __future__ import annotations

import logging


# Both h11 and httptools pass this deferred-formatting record to uvicorn.access.
_UVICORN_ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'


class QuerylessAccessFilter(logging.Filter):
    """Keep client, method, normalized path, HTTP version and status, never queries.

    Filtering the logger record (not just its console formatter) also protects
    downstream log handlers and monitoring integrations. Unexpected Uvicorn
    access record formats are suppressed rather than risking a raw URL leak.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            record.msg != _UVICORN_ACCESS_FORMAT
            or not isinstance(args, tuple)
            or len(args) != 5
            or not isinstance(args[2], str)
        ):
            return False
        client_addr, method, path_with_query, http_version, status = args
        path = path_with_query.partition("?")[0]
        record.args = (client_addr, method, path, http_version, status)
        return True


def configure_access_log_privacy() -> None:
    """Install before serving requests, including direct Uvicorn CLI launches."""
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, QuerylessAccessFilter) for item in logger.filters):
        logger.addFilter(QuerylessAccessFilter())
