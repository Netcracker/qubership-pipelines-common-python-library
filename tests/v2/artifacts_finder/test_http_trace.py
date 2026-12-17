import logging

import requests
from requests.structures import CaseInsensitiveDict

from qubership_pipelines_common_library.v2.artifacts_finder.providers.artifactory import ArtifactoryProvider
from qubership_pipelines_common_library.v2.artifacts_finder.utils.http_trace import TRACE_LOGGER_NAME, trace_http_response


def _response(body: bytes, content_type: str, status_code: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.headers = CaseInsensitiveDict({"Content-Type": content_type, "Set-Cookie": "session=hidden"})
    response._content = body
    response.request = requests.Request(
        "GET", "https://registry.example.com/repo/a.json", headers={"Authorization": "Bearer secret-token"}).prepare()
    return response


def test_trace_logs_request_and_response_with_masked_secret_headers(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b'{"name": "dd"}', "application/json"))

    assert "HTTP request GET https://registry.example.com/repo/a.json" in caplog.text
    assert "HTTP response GET https://registry.example.com/repo/a.json -> 200" in caplog.text
    assert '{"name": "dd"}' in caplog.text
    assert "secret-token" not in caplog.text
    assert "session=hidden" not in caplog.text
    assert "***" in caplog.text


def test_trace_does_not_log_a_binary_body(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b"PK\x03\x04zipdata", "application/zip"))

    assert "HTTP response GET" in caplog.text
    assert "HTTP response body" not in caplog.text


def test_trace_logs_the_body_of_an_error_response(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b"denied", "application/octet-stream", status_code=401))

    assert "HTTP response body: denied" in caplog.text


def test_trace_truncates_a_large_body(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b"x" * 5000, "text/plain"))

    assert "truncated, 5000 bytes total" in caplog.text
    assert "x" * 4097 not in caplog.text


def test_trace_does_not_read_a_streamed_body(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b'{"name": "dd"}', "application/json"), stream=True)

    assert "HTTP response GET" in caplog.text
    assert "HTTP response body" not in caplog.text


def test_trace_is_silent_above_debug(caplog):
    with caplog.at_level(logging.INFO, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b'{"name": "dd"}', "application/json"))

    assert caplog.records == []


def test_provider_sessions_trace_every_response():
    provider = ArtifactoryProvider(registry_url="https://registry.example.com")

    assert trace_http_response in provider.get_session().hooks["response"]


def test_trace_logs_urls_without_their_query(caplog):
    response = _response(b"", "text/plain", status_code=302)
    response.headers["Location"] = "https://bucket.example.com/a.json?X-Amz-Signature=signed-value"
    response.request = requests.Request(
        "GET", "https://registry.example.com/repo/a.json?token=query-secret").prepare()

    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(response)

    assert "https://registry.example.com/repo/a.json" in caplog.text
    assert "https://bucket.example.com/a.json" in caplog.text
    assert "query-secret" not in caplog.text
    assert "signed-value" not in caplog.text


def test_trace_logs_urls_without_their_user_info(caplog):
    response = _response(b"", "text/plain", status_code=302)
    response.headers["Location"] = "https://loc-user:loc-password@bucket.example.com:8443/a.json"
    response.request = requests.Request("GET", "https://url-user:url-password@registry.example.com/repo/a.json").prepare()

    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(response)

    assert "https://registry.example.com/repo/a.json" in caplog.text
    assert "https://bucket.example.com:8443/a.json" in caplog.text
    assert "password" not in caplog.text
    assert "user" not in caplog.text


def test_trace_logs_a_vendor_json_body(caplog):
    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(_response(b'{"results": []}', "application/vnd.org.jfrog.artifactory.search.GavcSearchResult+json"))

    assert '{"results": []}' in caplog.text


def test_trace_masks_registry_api_key_headers(caplog):
    response = _response(b"", "text/plain")
    response.request = requests.Request("GET", "https://registry.example.com/repo/a.json", headers={
        "X-JFrog-Art-Api": "jfrog-key", "X-Api-Key": "generic-key"}).prepare()

    with caplog.at_level(logging.DEBUG, logger=TRACE_LOGGER_NAME):
        trace_http_response(response)

    assert "jfrog-key" not in caplog.text
    assert "generic-key" not in caplog.text


def test_cli_log_level_turns_the_trace_off_under_a_debug_root_logger():
    from qubership_pipelines_common_library.v1.utils.utils_cli import _configure_global_logger

    root, trace_logger = logging.getLogger(), logging.getLogger(TRACE_LOGGER_NAME)
    saved = root.level, list(root.handlers), trace_logger.level
    try:
        _configure_global_logger(root, "INFO")

        assert root.level == logging.DEBUG
        assert not trace_logger.isEnabledFor(logging.DEBUG)
    finally:
        root.setLevel(saved[0])
        root.handlers[:] = saved[1]
        trace_logger.setLevel(saved[2])
