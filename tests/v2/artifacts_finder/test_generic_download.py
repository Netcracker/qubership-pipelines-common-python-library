from unittest.mock import MagicMock, patch

import pytest
import requests

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactProviderError
from qubership_pipelines_common_library.v2.artifacts_finder.providers.nexus import NexusProvider

URL = "https://mock.nexus.url/repository/helm/chart-1.0.0.tgz"


def streamed_response(chunks, status_code=200, text=""):
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.text = text
    response.headers = {}
    response.url = URL
    response.request = MagicMock(method="GET", url=URL)
    response.iter_content.side_effect = lambda chunk_size: iter(chunks)
    return response


def provider():
    return NexusProvider(registry_url="https://mock.nexus.url")


@patch("requests.sessions.Session.get")
def test_download_streams_the_body_in_large_chunks(session_get, tmp_path):
    session_get.return_value = streamed_response([b"first-", b"second"])
    target = tmp_path / "chart.tgz"

    provider().download_artifact(URL, target)

    assert target.read_bytes() == b"first-second"
    assert session_get.call_args.kwargs["stream"] is True
    session_get.return_value.iter_content.assert_called_once_with(chunk_size=NexusProvider.DOWNLOAD_CHUNK_SIZE)
    session_get.return_value.close.assert_called_once()


def test_download_chunk_size_is_one_megabyte():
    assert NexusProvider.DOWNLOAD_CHUNK_SIZE == 1024 * 1024


@patch("requests.sessions.Session.get")
def test_download_http_error_raises_and_writes_no_file(session_get, tmp_path):
    session_get.return_value = streamed_response([], status_code=404, text="missing")
    target = tmp_path / "chart.tgz"

    with pytest.raises(ArtifactProviderError) as error:
        provider().download_artifact(URL, target)

    assert error.value.status_code == 404
    assert not target.exists()
    session_get.return_value.iter_content.assert_not_called()
    session_get.return_value.close.assert_called_once()


@patch("requests.sessions.Session.get")
def test_download_broken_mid_body_removes_the_partial_file(session_get, tmp_path):
    def broken(chunk_size):
        yield b"partial"
        raise requests.exceptions.ChunkedEncodingError("connection reset")

    response = streamed_response([])
    response.iter_content.side_effect = broken
    session_get.return_value = response
    target = tmp_path / "chart.tgz"

    with pytest.raises(Exception, match="connection reset"):
        provider().download_artifact(URL, target)

    assert not target.exists()


@patch("requests.sessions.Session.get")
def test_download_connection_error_raises_and_writes_no_file(session_get, tmp_path):
    session_get.side_effect = requests.exceptions.ConnectionError("refused")
    target = tmp_path / "chart.tgz"

    with pytest.raises(Exception, match="refused"):
        provider().download_artifact(URL, target)

    assert not target.exists()
