import pytest

from helpers import (
    AWS_RELEASE_REPOSITORY,
    AWS_REPOSITORIES,
    GCP_AUDIENCE,
    GCP_RELEASE_REPOSITORY,
    GCP_REPOSITORIES,
    GCP_SERVICE_ACCOUNT_JSON,
    FakeCloudProvider,
    FakeHttp,
    azure_credentials,
    azure_registry_definition,
    client_with_aws_registry,
    client_with_gcp_registry,
    client_with_transport,
    copy_storage,
    gcp_credentials,
    gcp_federation_credentials,
    gcp_oidc_config,
    regdef,
)
from qubership_pipelines_common_library.v2.appregdef_client.client import AppRegDefClient
from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import RegistryDefinition
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError
from qubership_pipelines_common_library.v2.appregdef_client.utils.auth import RegistryAuthResolver
from qubership_pipelines_common_library.v2.appregdef_client.utils.provider import build_provider
from qubership_pipelines_common_library.v2.artifacts_finder.auth.aws_credentials import AwsCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.auth.azure_credentials import AzureCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.auth.gcp_credentials import GcpCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.model.credentials import Credentials
from qubership_pipelines_common_library.v2.artifacts_finder.providers import gcp_artifact_registry
from qubership_pipelines_common_library.v2.artifacts_finder.providers.artifactory import ArtifactoryProvider
from qubership_pipelines_common_library.v2.artifacts_finder.providers.aws_code_artifact import AwsCodeArtifactProvider
from qubership_pipelines_common_library.v2.artifacts_finder.providers.azure_artifacts import AzureArtifactsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.providers.nexus import NexusProvider


class TestProviders:

    def test_create_provider_maps_an_anonymous_artifactory_registry(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        data = regdef("artifactory-registry", repositories=[
            {"type": "snapshot", "url": "https://artifactory.example/artifactory/snapshots",
             "repoName": "snapshots"},
            {"type": "release", "url": "https://artifactory.example/artifactory/releases",
             "repoName": "releases"},
        ])
        data["authConfig"]["demo-auth"].update({
            "provider": "artifactory", "authMethod": "anonymous",
            "baseUrl": "https://artifactory.example/artifactory",
        })
        client.create_regdef(data)
        provider = client.create_provider("artifactory-registry")
        assert isinstance(provider, ArtifactoryProvider)
        assert provider.registry_url == "https://artifactory.example/artifactory"
        assert [base.url for base in provider._content_bases] == [
            "https://artifactory.example/artifactory/snapshots",
            "https://artifactory.example/artifactory/releases",
        ]

    def test_create_provider_maps_nexus_userpass_credentials(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"nexus-registry": {"nexus-read": {
            "username": "reader", "password": "s3cret",
        }}}})
        client = client_with_transport(storage, credentials=credentials)
        data = regdef("nexus-registry", auth_method="userPass", access_roles={"read": "nexus-read"},
                      repositories=[{"type": "release", "url": "https://nexus.example/repository/releases",
                                     "repoName": "releases"}])
        data["authConfig"]["demo-auth"].update({"provider": "nexus", "baseUrl": "https://nexus.example"})
        client.create_regdef(data)
        provider = client.create_provider("nexus-registry")
        assert isinstance(provider, NexusProvider)
        assert provider.registry_url == "https://nexus.example"
        assert [base.url for base in provider._content_bases] == ["https://nexus.example/repository/releases"]
        assert provider._session.auth.username == "reader"
        assert provider._session.auth.password == "s3cret"

    def test_create_provider_selects_the_requested_artifact_type(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        data = regdef("typed-registry")
        data["authConfig"]["demo-auth"].update({
            "provider": "artifactory", "authMethod": "anonymous", "baseUrl": "https://artifactory.example",
        })
        data["registries"].append({
            "artifactType": "maven",
            "authConfig": "demo-auth",
            "repositories": [{"type": "release", "url": "https://artifactory.example/maven-releases",
                              "repoName": "maven-releases"}],
        })
        client.create_regdef(data)
        provider = client.create_provider("typed-registry", artifact_type="maven")
        assert [base.url for base in provider._content_bases] == ["https://artifactory.example/maven-releases"]

    def test_build_provider_rejects_an_unsupported_provider(self):
        data = regdef("unsupported-registry")
        data["authConfig"]["demo-auth"]["provider"] = "unknown"
        resolver = RegistryAuthResolver(RegistryCredentials({"data": {}}))
        with pytest.raises(AppRegDefError, match="supported providers are artifactory, nexus, aws, gcp, azure"):
            build_provider(RegistryDefinition.from_dict(data), "mavenDD", "read", resolver)

    def test_create_provider_maps_aws_secret_credentials(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {"aws-read": {
            "accessKeyId": "AKIATEST", "secretAccessKey": "secret",
        }}}})
        monkeypatch.setattr(AwsCredentialsProvider, "get_credentials", lambda provider: Credentials(
            access_key="AKIATEST", secret_key="secret", session_token=None, region_name="eu-west-1"))
        client = client_with_aws_registry(
            storage, FakeHttp({}), credentials, repositories=AWS_REPOSITORIES)
        provider = client.create_provider("aws-registry")
        assert isinstance(provider, AwsCodeArtifactProvider)
        assert provider._domain == "my-domain"
        assert provider._repository == "maven-releases"
        assert provider._format == "maven"
        assert provider._credentials.access_key == "AKIATEST"
        assert provider._credentials.region_name == "eu-west-1"

    def test_create_provider_maps_aws_assume_role_credentials(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {
            "aws-role": {"roleArn": "arn:aws:iam::123456789012:role/demo"},
            "aws-source": {"accessKeyId": "AKIATEST", "secretAccessKey": "source-secret"},
        }}})
        seen = {}

        def fake_credentials(provider):
            seen.update(role_arn=provider.role_arn, role_session_name=provider.role_session_name)
            return Credentials(access_key="ASSUMED", secret_key="assumed-secret",
                               session_token="assumed-token", region_name="eu-west-1")

        monkeypatch.setattr(AwsCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_aws_registry(
            storage, FakeHttp({}), credentials, auth_method="assumeRole",
            awsSourceCredentialsId="aws-source", awsRoleSessionPrefix="test-session",
            repositories=[AWS_RELEASE_REPOSITORY])
        provider = client.create_provider("aws-registry")
        assert seen == {"role_arn": "arn:aws:iam::123456789012:role/demo",
                        "role_session_name": "test-session"}
        assert provider._credentials.access_key == "ASSUMED"

    def test_create_provider_reuses_cached_cloud_credentials(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {"aws-read": {
            "accessKeyId": "AKIATEST", "secretAccessKey": "secret",
        }}}})
        calls = []

        def fake_credentials(provider):
            calls.append(provider)
            return Credentials(access_key="AKIATEST", secret_key="secret",
                               session_token=None, region_name="eu-west-1")

        monkeypatch.setattr(AwsCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_aws_registry(
            storage, FakeHttp({}), credentials, repositories=AWS_REPOSITORIES)
        client.create_provider("aws-registry")
        client.create_provider("aws-registry")
        assert len(calls) == 1

    def test_create_provider_rejects_anonymous_cloud_profiles(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_aws_registry(
            storage, FakeHttp({}), RegistryCredentials({"data": {}}), auth_method="anonymous",
            repositories=[AWS_RELEASE_REPOSITORY])
        with pytest.raises(AppRegDefError, match="cloud providers require credentials"):
            client.create_provider("aws-registry")

    def test_create_provider_maps_gcp_service_account(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        seen = {}

        def fake_credentials(provider):
            seen["key"] = provider.service_account_key_content
            return Credentials(google_credentials_object="google-credentials")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        monkeypatch.setattr(gcp_artifact_registry, "GcpArtifactRegistryProvider", FakeCloudProvider)
        client = client_with_gcp_registry(
            storage, FakeHttp({}), gcp_credentials(), gcpRegProject="demo-project", gcpRegion="europe-west1",
            repositories=GCP_REPOSITORIES)
        provider = client.create_provider("gcp-registry")
        assert isinstance(provider, FakeCloudProvider)
        assert seen["key"] == GCP_SERVICE_ACCOUNT_JSON
        assert provider.kwargs["project"] == "demo-project"
        assert provider.kwargs["region_name"] == "europe-west1"
        assert provider.kwargs["repository"] == "maven-releases"
        assert provider.kwargs["credentials"].google_credentials_object == "google-credentials"

    def test_create_provider_maps_gcp_federation(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        token_path = tmp_path / "oidc-token.txt"
        token_path.write_text("token", encoding="utf-8")
        seen = {}

        def fake_credentials(provider):
            seen.update(audience=provider.audience, source=dict(provider.oidc_credential_source))
            return Credentials(google_credentials_object="google-credentials")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        monkeypatch.setattr(gcp_artifact_registry, "GcpArtifactRegistryProvider", FakeCloudProvider)
        client = client_with_gcp_registry(
            storage, FakeHttp({}), gcp_federation_credentials(), auth_method="federation",
            gcpOIDC=gcp_oidc_config(token_path), gcpRegProject="demo-project", gcpRegion="europe-west1",
            repositories=[GCP_RELEASE_REPOSITORY])
        provider = client.create_provider("gcp-registry")
        assert seen == {"audience": GCP_AUDIENCE, "source": {"file": str(token_path)}}
        assert provider.kwargs["repository"] == "maven-releases"

    @pytest.mark.parametrize("missing", ["gcpRegProject", "gcpRegion"])
    def test_create_provider_requires_gcp_project_and_region(self, tmp_path, missing):
        storage = copy_storage(tmp_path)
        fields = {"gcpRegProject": "demo-project", "gcpRegion": "europe-west1"}
        fields.pop(missing)
        client = client_with_gcp_registry(
            storage, FakeHttp({}), gcp_credentials(), repositories=[GCP_RELEASE_REPOSITORY], **fields)
        with pytest.raises(AppRegDefError, match=f"needs {missing}"):
            client.create_provider("gcp-registry")

    def test_build_provider_maps_azure_oauth2(self, monkeypatch):
        monkeypatch.setattr(AzureCredentialsProvider, "get_credentials",
                            lambda provider: Credentials(access_token="azure-token", tenant_id="tenant-id"))
        resolver = RegistryAuthResolver(azure_credentials())
        provider = build_provider(azure_registry_definition(), "mavenDD", "read", resolver)
        assert isinstance(provider, AzureArtifactsProvider)
        assert provider.organization == "org"
        assert provider.project == "project"
        assert provider.feed == "feed-one"
        assert provider._credentials.access_token == "azure-token"

    @pytest.mark.parametrize("missing", ["azureOrganization", "azureProject"])
    def test_build_provider_requires_azure_organization_and_project(self, missing):
        resolver = RegistryAuthResolver(RegistryCredentials({"data": {}}))
        with pytest.raises(AppRegDefError, match=f"needs {missing}"):
            build_provider(azure_registry_definition(**{missing: None}), "mavenDD", "read", resolver)

    def test_create_provider_requires_base_url(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        data = regdef("no-base-url-registry")
        data["authConfig"]["demo-auth"].update({"provider": "artifactory", "authMethod": "anonymous"})
        client.create_regdef(data)
        with pytest.raises(AppRegDefError, match="needs baseUrl"):
            client.create_provider("no-base-url-registry")

    def test_create_provider_requires_repository_names(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        data = regdef("unnamed-repo-registry", repositories=[
            {"type": "release", "url": "https://artifactory.example/releases"},
        ])
        data["authConfig"]["demo-auth"].update({
            "provider": "artifactory", "authMethod": "anonymous", "baseUrl": "https://artifactory.example",
        })
        client.create_regdef(data)
        with pytest.raises(AppRegDefError, match="needs repoName"):
            client.create_provider("unnamed-repo-registry")

    def test_create_provider_rejects_a_v1_registry(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(AppRegDefError, match="v2 RegistryDefinitions only"):
            client.create_provider("legacy-registry")
