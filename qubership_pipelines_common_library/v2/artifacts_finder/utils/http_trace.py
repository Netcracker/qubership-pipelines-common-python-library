import logging
from urllib.parse import urlsplit, urlunsplit

import requests

TRACE_LOGGER_NAME = "qubership_pipelines_common_library.http"
SECRET_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-jfrog-art-api", "x-api-key"}
LOGGED_BODY_TYPES = ("application/xml", "application/json")
LOGGED_BODY_TYPE_SUFFIXES = ("+xml", "+json")
MAX_LOGGED_BODY_BYTES = 4096

_logger = logging.getLogger(TRACE_LOGGER_NAME)


def url_for_log(url: str) -> str:
    """Return `url` without its user info, query, and fragment, so that no credential in it reaches a log."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _header_for_log(key: str, value: str) -> str:
    if key.lower() in SECRET_HEADERS:
        return "***"
    if key.lower() == "location":
        return url_for_log(value)
    return value


def _headers_for_log(headers) -> dict:
    return {key: _header_for_log(key, value) for key, value in (headers or {}).items()}


def _is_text_type(content_type: str) -> bool:
    return (content_type.startswith("text/") or content_type in LOGGED_BODY_TYPES
            or content_type.endswith(LOGGED_BODY_TYPE_SUFFIXES))


def _body_for_log(response: requests.Response) -> str | None:
    content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
    if response.status_code < 400 and not _is_text_type(content_type):
        return None
    body = response.content or b""
    logged = body[:MAX_LOGGED_BODY_BYTES].decode("utf-8", errors="replace")
    if len(body) > MAX_LOGGED_BODY_BYTES:
        logged += f"\n... truncated, {len(body)} bytes total"
    return logged


def trace_http_response(response: requests.Response, *args, **kwargs) -> requests.Response:
    """Log a request and its response at DEBUG: secret headers masked, URL credentials and queries dropped, text body truncated."""
    if not _logger.isEnabledFor(logging.DEBUG):
        return response
    request = response.request
    _logger.debug("HTTP request %s %s\nheaders: %s", request.method, url_for_log(request.url),
                  _headers_for_log(request.headers))
    _logger.debug("HTTP response %s %s -> %s\nheaders: %s", request.method, url_for_log(request.url),
                  response.status_code, _headers_for_log(response.headers))
    if not kwargs.get("stream") and request.method != "HEAD":
        body = _body_for_log(response)
        if body is not None:
            _logger.debug("HTTP response body: %s", body)
    return response
