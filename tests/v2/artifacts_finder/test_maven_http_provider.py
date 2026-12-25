from unittest.mock import Mock, patch

import pytest
import requests

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactProviderError
from qubership_pipelines_common_library.v2.artifacts_finder.providers.maven_http import MavenHttpProvider

REGISTRY_URL = "https://maven.example.com/maven/app/"
DEMO = Artifact(group_id="com.example", artifact_id="demo", version="1.0.0", extension="json")


def _head(status_code=200):
    response = Mock()
    response.status_code = status_code
    response.headers = {}
    response.close = Mock()
    return response


@patch('requests.sessions.Session.head')
@patch('requests.sessions.Session.get')
def test_without_repositories_resolves_under_registry_url(session_get, session_head):
    session_head.return_value = _head()

    result = MavenHttpProvider(registry_url=REGISTRY_URL).search_artifacts(DEMO)

    assert result.method == "direct"
    assert result.urls == ["https://maven.example.com/maven/app/com/example/demo/1.0.0/demo-1.0.0.json"]
    assert result.matches[0].repository is None
    session_get.assert_not_called()


@patch('requests.sessions.Session.head')
@patch('requests.sessions.Session.get')
def test_repositories_are_resolved_in_order_under_registry_url(session_get, session_head):
    session_head.side_effect = [_head(status_code=404), _head()]

    result = MavenHttpProvider(registry_url=REGISTRY_URL, repositories=["snapshots", "releases"]).search_artifacts(DEMO)

    assert result.urls == ["https://maven.example.com/maven/app/releases/com/example/demo/1.0.0/demo-1.0.0.json"]
    assert result.matches[0].repository == "releases"
    session_get.assert_not_called()


@pytest.mark.parametrize("repositories", [None, ["releases"]], ids=["registry-url", "repositories"])
@patch('requests.sessions.Session.head')
@patch('requests.sessions.Session.get')
def test_miss_is_an_empty_result_without_search(session_get, session_head, repositories):
    session_head.return_value = _head(status_code=404)

    result = MavenHttpProvider(registry_url=REGISTRY_URL, repositories=repositories).search_artifacts(DEMO)

    assert result.matches == []
    session_get.assert_not_called()


@pytest.mark.parametrize("artifact", [
    Artifact(group_id="com.example", artifact_id="demo", version="1.*", extension="json"),
    Artifact(artifact_id="demo", version="1.0.0", extension="json"),
], ids=["version-wildcard", "no-group-id"])
@patch('requests.sessions.Session.head')
@patch('requests.sessions.Session.get')
def test_search_only_request_is_refused(session_get, session_head, artifact):
    with pytest.raises(ArtifactProviderError, match="resolves only a 'group_id' and a version without wildcards"):
        MavenHttpProvider(registry_url=REGISTRY_URL).search_artifacts(artifact)

    session_get.assert_not_called()
    session_head.assert_not_called()


def _authorization(provider: MavenHttpProvider) -> str:
    request = provider.get_session().prepare_request(requests.Request("GET", "https://maven.example.com/a.json"))
    return request.headers.get("Authorization")


def test_token_is_sent_as_bearer_authorization():
    assert _authorization(MavenHttpProvider(registry_url=REGISTRY_URL, token="cloud-token")) == "Bearer cloud-token"


def test_password_is_sent_as_basic_authorization():
    provider = MavenHttpProvider(registry_url=REGISTRY_URL, username="aws", password="cloud-token")

    assert _authorization(provider).startswith("Basic ")


def test_token_is_not_replaced_by_netrc_credentials(tmp_path, monkeypatch):
    netrc_file = tmp_path / "netrc"
    netrc_file.write_text("machine maven.example.com login netrc-user password netrc-password\n")
    monkeypatch.setenv("NETRC", str(netrc_file))

    assert _authorization(MavenHttpProvider(registry_url=REGISTRY_URL, token="cloud-token")) == "Bearer cloud-token"


def test_password_and_token_together_are_refused():
    with pytest.raises(ValueError, match="either 'password' or 'token'"):
        MavenHttpProvider(registry_url=REGISTRY_URL, username="user", password="pw", token="cloud-token")


def test_provider_name():
    assert MavenHttpProvider(registry_url=REGISTRY_URL).get_provider_name() == "maven_http"
