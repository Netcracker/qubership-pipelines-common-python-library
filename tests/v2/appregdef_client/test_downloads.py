import asyncio
import base64
import json
import logging

import pytest
import yaml

from helpers import (
    AWS_ARTIFACT_URL,
    AZURE_ARTIFACT_URL,
    DEMO_ARTIFACT_URL,
    GCP_ARTIFACT_URL,
    GCP_AUDIENCE,
    GCP_SERVICE_ACCOUNT_JSON,
    GCP_SERVICE_ACCOUNT_SECRET,
    GCP_STS_URL,
    PARALLEL_RELEASE_BASE,
    PARALLEL_RELEASE_URL,
    PARALLEL_SNAPSHOT_BASE,
    PARALLEL_SNAPSHOT_URL,
    SNAPSHOT_METADATA,
    USERPASS_ARTIFACT_URL,
    FakeHttp,
    FakeResponse,
    FakeSecretManager,
    appdef,
    artifact_url,
    azure_credentials,
    basic_authorization,
    client_with_aws_registry,
    client_with_azure_registry,
    client_with_gcp_registry,
    client_with_parallel_registry,
    client_with_responses,
    client_with_two_repositories,
    client_with_userpass_registry,
    copy_storage,
    gcp_credentials,
    gcp_federation_credentials,
    gcp_oidc_config,
    regdef,
    v1_regdef_with_credentials,
    v1_regdef_with_nulls,
)
from qubership_pipelines_common_library.v2.appregdef_client.client import AppRegDefClient
from qubership_pipelines_common_library.v2.appregdef_client.model.bulk import (
    BulkDownloadError,
    BulkDownloadReportStatus,
    BulkDownloadStatus,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import RegistryDefinition
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    AppRegDefError,
    ArtifactDownloadError,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import KIND_REG_DEF
from qubership_pipelines_common_library.v2.appregdef_client.model.strategy import RepositoryOrderStrategy
from qubership_pipelines_common_library.v2.appregdef_client.utils.auth import RegistryAuthResolver
from qubership_pipelines_common_library.v2.appregdef_client.utils.repository import LocalDefinitionsRepository
from qubership_pipelines_common_library.v2.artifacts_finder.auth.aws_credentials import AwsCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.auth.azure_credentials import AzureCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.auth.gcp_credentials import GcpCredentialsProvider
from qubership_pipelines_common_library.v2.artifacts_finder.model.credentials import Credentials


LEGACY_SNAPSHOT_METADATA = (
    b"<metadata><versioning><snapshot><timestamp>20240101.010101</timestamp>"
    b"<buildNumber>1</buildNumber></snapshot></versioning></metadata>"
)

USERPASS_CREDENTIALS_DOCUMENT = (
    "kind: RegistryCredentials\n"
    "version: v1\n"
    "data:\n"
    "  userpass-registry:\n"
    "    demo-read:\n"
    "      username: reader\n"
    "      password: s3cret\n"
)


class TestDownloads:

    def test_custom_strategy_normalizes_aliases_and_deduplicates(self):
        strategy = RepositoryOrderStrategy.custom(["release", "targetRelease", "snapshot"])
        assert strategy.keys == ("release", "snapshot")

    def test_custom_strategy_rejects_an_empty_order(self):
        with pytest.raises(AppRegDefError, match="at least one repository"):
            RepositoryOrderStrategy.custom([])

    def test_download_release_to_a_file_target(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = DEMO_ARTIFACT_URL
        client, http = client_with_responses(storage, {url: FakeResponse(200, b'{"kind": "dd"}')})
        target = tmp_path / "out" / "dd-file.json"
        result = client.download_artifact("demo-app:1.0.0", target)
        assert result == target
        assert target.read_bytes() == b'{"kind": "dd"}'
        assert http.calls == [url]

    def test_download_logs_start_and_result(self, tmp_path, caplog):
        storage = copy_storage(tmp_path)
        client, _ = client_with_responses(storage, {DEMO_ARTIFACT_URL: FakeResponse(200, b"{}")})
        with caplog.at_level(logging.INFO):
            result = client.download_artifact("demo-app:1.0.0", tmp_path / "out.json")
        messages = [record.getMessage() for record in caplog.records]
        assert "Downloading artifact 'demo-app:1.0.0'..." in messages
        assert f"Downloaded artifact 'demo-app:1.0.0' from registry 'demo-registry' to '{result}'" in messages

    @pytest.mark.parametrize("precreated", [True, False], ids=["existing-directory", "suffixless-target"])
    def test_download_release_to_a_directory_uses_the_envgene_layout(self, tmp_path, precreated):
        storage = copy_storage(tmp_path)
        url = DEMO_ARTIFACT_URL
        client, _ = client_with_responses(storage, {url: FakeResponse(200, b"{}")})
        target_dir = tmp_path / "artifacts"
        if precreated:
            target_dir.mkdir()
        result = client.download_artifact("demo-app:1.0.0", target_dir)
        assert result == target_dir / "demo-app" / "1.0.0" / "dd.json"
        assert result.read_bytes() == b"{}"

    def test_download_solution_descriptor_writes_sd_yaml(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = ("https://example.invalid/maven-releases/com/example/sd-app/"
               "1.0.0/sd-app-1.0.0.json")
        client, _ = client_with_responses(storage, {url: FakeResponse(200, b"{}")})
        payload = appdef("sd-app")
        payload["solutionDescriptor"] = True
        client.create_appdef(payload)
        target_dir = tmp_path / "artifacts"
        target_dir.mkdir()
        result = client.download_artifact("sd-app:1.0.0", target_dir)
        assert result == target_dir / "sd-app" / "1.0.0" / "sd.yaml"

    def test_download_v1_probes_repositories_in_declaration_order(self, tmp_path):
        storage = copy_storage(tmp_path)
        base = "https://nexus.example.invalid/repository"
        urls = [
            f"{base}/maven-snapshots/com/example/legacy-app/1.0.0/legacy-app-1.0.0.json",
            f"{base}/maven-staging/com/example/legacy-app/1.0.0/legacy-app-1.0.0.json",
            f"{base}/maven-releases/com/example/legacy-app/1.0.0/legacy-app-1.0.0.json",
        ]
        client, http = client_with_responses(storage, {
            urls[0]: FakeResponse(404),
            urls[1]: FakeResponse(404),
            urls[2]: FakeResponse(200, b"{}"),
        })
        client.create_appdef(appdef("legacy-app", registry_name="legacy-registry"))
        result = client.download_artifact("legacy-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.calls == urls

    def test_download_v2_probes_repositories_in_declaration_order(self, tmp_path):
        storage = copy_storage(tmp_path)
        snapshot_url = ("https://example.invalid/maven-snapshots/com/example/ordered-app/"
                        "1.0.0/ordered-app-1.0.0.json")
        release_url = ("https://example.invalid/maven-releases/com/example/ordered-app/"
                       "1.0.0/ordered-app-1.0.0.json")
        http = FakeHttp({
            snapshot_url: FakeResponse(404),
            release_url: FakeResponse(200, b"{}"),
        })
        client = client_with_two_repositories(storage, http, "ordered-registry", "ordered-app")
        client.download_artifact("ordered-app:1.0.0", tmp_path / "out.json")
        assert http.calls == [snapshot_url, release_url]

    @pytest.mark.parametrize("repository_key", ["release", "targetRelease"])
    def test_download_custom_strategy_probes_only_the_listed_repositories(self, tmp_path, repository_key):
        storage = copy_storage(tmp_path)
        release_url = ("https://example.invalid/maven-releases/com/example/ordered-app/"
                       "1.0.0/ordered-app-1.0.0.json")
        http = FakeHttp({release_url: FakeResponse(200, b"{}")})
        client = client_with_two_repositories(storage, http, "ordered-registry", "ordered-app")
        client.download_artifact("ordered-app:1.0.0", tmp_path / "out.json",
                                 strategy=RepositoryOrderStrategy.custom([repository_key]))
        assert http.calls == [release_url]

    def test_download_keeps_duplicate_url_repository_types(self, tmp_path):
        storage = copy_storage(tmp_path)
        shared = "https://example.invalid/shared"
        artifact = f"{shared}/com/example/same-url-app/1.0.0/same-url-app-1.0.0.json"
        client, http = client_with_responses(storage, {artifact: FakeResponse(200, b"{}")})
        client.create_regdef(regdef("same-url-registry", repositories=[
            {"type": "snapshot", "url": shared},
            {"type": "release", "url": shared},
        ]))
        client.create_appdef(appdef("same-url-app", registry_name="same-url-registry"))

        result = client.download_artifact(
            "same-url-app:1.0.0", tmp_path / "out.json",
            strategy=RepositoryOrderStrategy.custom(["release"]))
        assert result.read_bytes() == b"{}"
        assert http.calls == [artifact]

        http.requests.clear()
        client.download_artifact("same-url-app:1.0.0", tmp_path / "out-default.json")
        assert http.calls == [artifact]

    def test_download_custom_strategy_maps_a_v1_repository_key(self, tmp_path):
        storage = copy_storage(tmp_path)
        base = "https://nexus.example.invalid/repository"
        release_url = f"{base}/maven-releases/com/example/legacy-app/1.0.0/legacy-app-1.0.0.json"
        client, http = client_with_responses(storage, {release_url: FakeResponse(200, b"{}")})
        client.create_appdef(appdef("legacy-app", registry_name="legacy-registry"))
        client.download_artifact("legacy-app:1.0.0", tmp_path / "out.json",
                                 strategy=RepositoryOrderStrategy.custom(["release"]))
        assert http.calls == [release_url]

    def test_download_v1_registry_uses_basic_auth_from_credentials_id(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = ("https://nexus.example.invalid/repository/maven-releases/com/example/"
               "legacy-auth-app/1.0.0/legacy-auth-app-1.0.0.json")
        credentials = RegistryCredentials({"data": {"legacy-auth-registry": {"legacy-read": {
            "username": "reader", "password": "s3cret",
        }}}})
        client, http = client_with_responses(storage, {url: FakeResponse(200, b"{}")}, credentials=credentials)
        client.create_regdef(v1_regdef_with_credentials("legacy-auth-registry", "legacy-read"))
        client.create_appdef(appdef("legacy-auth-app", registry_name="legacy-auth-registry"))
        result = client.download_artifact("legacy-auth-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("reader", "s3cret")

    def test_download_v1_registry_reports_a_missing_cred_id(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"legacy-auth-registry": {}}})
        client, _ = client_with_responses(storage, {}, credentials=credentials)
        client.create_regdef(v1_regdef_with_credentials("legacy-auth-registry", "legacy-read"))
        client.create_appdef(appdef("legacy-auth-app", registry_name="legacy-auth-registry"))
        with pytest.raises(AppRegDefError, match="no credId 'legacy-read'"):
            client.download_artifact("legacy-auth-app:1.0.0", tmp_path / "out.json")

    def test_download_custom_strategy_rejects_an_unknown_repository(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, _ = client_with_responses(storage, {})
        with pytest.raises(AppRegDefError, match="unknown repositories: prod"):
            client.download_artifact("demo-app:1.0.0", tmp_path / "out.json",
                                     strategy=RepositoryOrderStrategy.custom(["prod"]))

    def test_download_parallel_returns_the_first_successful_repository(self, tmp_path):
        storage = copy_storage(tmp_path)
        http = FakeHttp(
            {PARALLEL_SNAPSHOT_URL: FakeResponse(200, b'{"slow": true}'),
             PARALLEL_RELEASE_URL: FakeResponse(200, b'{"fast": true}')},
            delays={PARALLEL_SNAPSHOT_URL: 0.05},
        )
        client = client_with_parallel_registry(storage, http)
        result = client.download_artifact("parallel-app:1.0.0", tmp_path / "out.json",
                                          strategy=RepositoryOrderStrategy.parallel())
        assert result.read_bytes() == b'{"fast": true}'

    def test_download_parallel_lets_a_success_win_over_an_auth_failure(self, tmp_path):
        storage = copy_storage(tmp_path)
        http = FakeHttp({
            PARALLEL_SNAPSHOT_URL: FakeResponse(401),
            PARALLEL_RELEASE_URL: FakeResponse(200, b'{"ok": true}'),
        })
        client = client_with_parallel_registry(storage, http)
        result = client.download_artifact("parallel-app:1.0.0", tmp_path / "out.json",
                                          strategy=RepositoryOrderStrategy.parallel())
        assert result.read_bytes() == b'{"ok": true}'

    def test_download_parallel_reports_authentication_failure_when_nothing_succeeds(self, tmp_path):
        storage = copy_storage(tmp_path)
        http = FakeHttp({
            PARALLEL_SNAPSHOT_URL: FakeResponse(401),
            PARALLEL_RELEASE_URL: FakeResponse(403),
        })
        client = client_with_parallel_registry(storage, http)
        with pytest.raises(ArtifactDownloadError, match="authentication failed") as error:
            client.download_artifact("parallel-app:1.0.0", tmp_path / "out.json",
                                     strategy=RepositoryOrderStrategy.parallel())
        assert [attempt.status for attempt in error.value.attempts] == [401, 403]

    def test_download_parallel_with_one_repository_succeeds(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = DEMO_ARTIFACT_URL
        client, http = client_with_responses(storage, {url: FakeResponse(200, b"{}")})
        result = client.download_artifact("demo-app:1.0.0", tmp_path / "out.json",
                                          strategy=RepositoryOrderStrategy.parallel())
        assert result.read_bytes() == b"{}"
        assert http.calls == [url]

    def test_download_rejects_a_running_event_loop(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_parallel_registry(storage, FakeHttp({}))

        async def call():
            client.download_artifact("parallel-app:1.0.0", tmp_path / "out.json")

        with pytest.raises(RuntimeError, match="running event loop"):
            asyncio.run(call())

    def test_download_resolves_snapshot_metadata(self, tmp_path):
        storage = copy_storage(tmp_path)
        folder = ("https://example.invalid/maven-releases/com/example/demo-app/"
                  "1.0.0-SNAPSHOT")
        metadata_url = f"{folder}/maven-metadata.xml"
        file_url = f"{folder}/demo-app-1.0.0-20240101.010101-1.json"
        client, http = client_with_responses(storage, {
            metadata_url: FakeResponse(200, SNAPSHOT_METADATA),
            file_url: FakeResponse(200, b'{"snapshot": true}'),
        })
        result = client.download_artifact("demo-app:1.0.0-SNAPSHOT", tmp_path / "out.json")
        assert result.read_bytes() == b'{"snapshot": true}'
        assert http.calls == [metadata_url, file_url]

    def test_download_resolves_snapshot_metadata_in_parallel(self, tmp_path):
        storage = copy_storage(tmp_path)
        snapshot_folder = f"{PARALLEL_SNAPSHOT_BASE}/com/example/parallel-app/1.0.0-SNAPSHOT"
        metadata_url = f"{snapshot_folder}/maven-metadata.xml"
        file_url = f"{snapshot_folder}/parallel-app-1.0.0-20240101.010101-1.json"
        release_metadata_url = f"{PARALLEL_RELEASE_BASE}/com/example/parallel-app/1.0.0-SNAPSHOT/maven-metadata.xml"
        http = FakeHttp({
            metadata_url: FakeResponse(200, SNAPSHOT_METADATA),
            file_url: FakeResponse(200, b'{"snapshot": true}'),
            release_metadata_url: FakeResponse(404),
        })
        client = client_with_parallel_registry(storage, http)
        result = client.download_artifact("parallel-app:1.0.0-SNAPSHOT", tmp_path / "out.json",
                                          strategy=RepositoryOrderStrategy.parallel())
        assert result.read_bytes() == b'{"snapshot": true}'

    def test_download_resolves_legacy_snapshot_metadata(self, tmp_path):
        storage = copy_storage(tmp_path)
        folder = "https://example.invalid/maven-releases/com/example/demo-app/1.0.0-SNAPSHOT"
        metadata_url = f"{folder}/maven-metadata.xml"
        file_url = f"{folder}/demo-app-1.0.0-20240101.010101-1.json"
        client, http = client_with_responses(storage, {
            metadata_url: FakeResponse(200, LEGACY_SNAPSHOT_METADATA),
            file_url: FakeResponse(200, b'{"legacy": true}'),
        })
        result = client.download_artifact("demo-app:1.0.0-SNAPSHOT", tmp_path / "out.json")
        assert result.read_bytes() == b'{"legacy": true}'
        assert http.calls == [metadata_url, file_url]

    def test_download_tries_the_snapshot_folder_before_the_exact_one(self, tmp_path):
        storage = copy_storage(tmp_path)
        version = "1.0.0-20240101.010101-1"
        base = "https://example.invalid/maven-releases/com/example/demo-app"
        first_url = f"{base}/1.0.0-SNAPSHOT/demo-app-{version}.json"
        second_url = f"{base}/{version}/demo-app-{version}.json"
        client, http = client_with_responses(storage, {
            first_url: FakeResponse(404),
            second_url: FakeResponse(200, b"{}"),
        })
        result = client.download_artifact(f"demo-app:{version}", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.calls == [first_url, second_url]

    def test_download_requires_a_maven_dd_entry(self, tmp_path):
        storage = copy_storage(tmp_path)
        data = regdef("no-dd-registry")
        data["registries"][0]["artifactType"] = "maven"
        client, _ = client_with_responses(storage, {})
        client.create_regdef(data)
        client.create_appdef(appdef("no-dd-app", registry_name="no-dd-registry"))
        with pytest.raises(AppRegDefError, match="no 'mavenDD'"):
            client.download_artifact("no-dd-app:1.0.0", tmp_path / "out.json")

    def test_resolver_rejects_an_unsupported_auth_method(self):
        data = regdef("unsupported-auth-registry")
        data["authConfig"]["demo-auth"] = {
            "provider": "gcp",
            "authMethod": "oauth2-client",
            "accessRoles": {"read": "demo-creds"},
        }
        registry = RegistryDefinition.from_dict(data)
        with pytest.raises(AppRegDefError) as error:
            RegistryAuthResolver().resolve(registry, "read")
        message = str(error.value)
        assert "supported methods are" in message
        for method in ("anonymous", "userPass", "oauth2", "serviceAccount", "federation", "secret", "assumeRole"):
            assert method in message

    def test_download_aws_secret_uses_a_codeartifact_token(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({AWS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = RegistryCredentials({"data": {"aws-registry": {"aws-read": {
            "accessKeyId": "AKIATEST", "secretAccessKey": "secret",
        }}}})
        monkeypatch.setattr(AwsCredentialsProvider, "get_codeartifact_authorization_token",
                            lambda self, domain: f"token-for-{domain}")
        client = client_with_aws_registry(storage, http, credentials)
        result = client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("aws", "token-for-my-domain")

    def test_download_aws_secret_requires_aws_region(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {}}})
        client = client_with_aws_registry(storage, FakeHttp({}), credentials, remove_fields=("awsRegion",))
        with pytest.raises(AppRegDefError, match="needs awsRegion"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_aws_secret_rejects_ecr_for_maven(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {}}})
        client = client_with_aws_registry(storage, FakeHttp({}), credentials, awsService="ecr")
        with pytest.raises(AppRegDefError, match="only codeArtifact"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_aws_secret_requires_access_keys(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {"aws-read": {"accessKeyId": "AKIATEST"}}}})
        client = client_with_aws_registry(storage, FakeHttp({}), credentials)
        with pytest.raises(AppRegDefError, match="needs accessKeyId and secretAccessKey"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_aws_assume_role_uses_source_credentials(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({AWS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = RegistryCredentials({"data": {"aws-registry": {
            "aws-role": {"roleArn": "arn:aws:iam::123456789012:role/demo"},
            "aws-source": {"accessKeyId": "AKIATEST", "secretAccessKey": "source-secret",
                           "sessionToken": "source-token"},
        }}})

        def fake_token(provider, domain):
            assert provider.access_key == "AKIATEST"
            assert provider.secret_key == "source-secret"
            assert provider.session_token == "source-token"
            assert provider.role_arn == "arn:aws:iam::123456789012:role/demo"
            assert provider.role_session_name == "test-session"
            return f"token-for-{domain}"

        monkeypatch.setattr(AwsCredentialsProvider, "get_codeartifact_authorization_token", fake_token)
        client = client_with_aws_registry(
            storage, http, credentials, auth_method="assumeRole",
            awsSourceCredentialsId="aws-source", awsRoleSessionPrefix="test-session",
        )
        result = client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("aws", "token-for-my-domain")

    def test_download_aws_assume_role_requires_source_credentials_id(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {
            "aws-role": {"roleArn": "arn:aws:iam::123456789012:role/demo"},
        }}})
        client = client_with_aws_registry(storage, FakeHttp({}), credentials, auth_method="assumeRole")
        with pytest.raises(AppRegDefError, match="needs awsSourceCredentialsId"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_aws_assume_role_requires_role_arn(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {"aws-role": {}}}})
        client = client_with_aws_registry(storage, FakeHttp({}), credentials, auth_method="assumeRole")
        with pytest.raises(AppRegDefError, match="needs roleArn"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_aws_assume_role_requires_source_access_keys(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {
            "aws-role": {"roleArn": "arn:aws:iam::123456789012:role/demo"},
            "aws-source": {"accessKeyId": "AKIATEST"},
        }}})
        client = client_with_aws_registry(
            storage, FakeHttp({}), credentials, auth_method="assumeRole", awsSourceCredentialsId="aws-source",
        )
        with pytest.raises(AppRegDefError, match="awsSourceCredentialsId 'aws-source' needs accessKeyId and secretAccessKey"):
            client.download_artifact("aws-app:1.0.0", tmp_path / "out.json")

    def test_download_azure_oauth2_uses_an_access_token(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({AZURE_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = azure_credentials()
        monkeypatch.setattr(AzureCredentialsProvider, "get_credentials",
                            lambda self: Credentials(access_token="azure-token"))
        client = client_with_azure_registry(storage, http, credentials)
        result = client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("", "azure-token")

    def test_download_azure_oauth2_requests_the_artifacts_scope(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({AZURE_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = azure_credentials()
        seen = {}

        def fake_credentials(provider):
            seen["tenant"] = provider.tenant_id
            seen["data"] = dict(provider._auth_data)
            return Credentials(access_token="azure-token")

        monkeypatch.setattr(AzureCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_azure_registry(storage, http, credentials)
        client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")
        assert seen["tenant"] == "tenant-id"
        assert seen["data"] == {
            "grant_type": "client_credentials",
            "client_id": "client-id",
            "client_secret": "client-secret",
            "scope": "499b84ac-1321-427f-aa17-267ca6975798/.default",
        }

    def test_download_azure_oauth2_merges_custom_token_params(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({AZURE_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = azure_credentials()
        seen = {}

        def fake_credentials(provider):
            seen.update(provider._auth_data)
            return Credentials(access_token="azure-token")

        monkeypatch.setattr(AzureCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_azure_registry(
            storage, http, credentials,
            azureOAuth2Params={"scope": "https://example.invalid/.default"},
        )
        client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")
        assert seen["scope"] == "https://example.invalid/.default"
        assert seen["grant_type"] == "client_credentials"
        assert seen["client_id"] == "client-id"

    def test_download_azure_oauth2_requires_tenant(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = azure_credentials()
        client = client_with_azure_registry(
            storage, FakeHttp({}), credentials, remove_fields=("azureTenantId",),
        )
        with pytest.raises(AppRegDefError, match="needs azureTenantId"):
            client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")

    def test_download_azure_oauth2_rejects_acr_for_maven(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = azure_credentials()
        client = client_with_azure_registry(
            storage, FakeHttp({}), credentials,
            azureService="acr", azureACRName="myregistry",
        )
        with pytest.raises(AppRegDefError, match="only artifacts"):
            client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")

    def test_download_azure_oauth2_requires_client_credentials(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = azure_credentials(client_secret=None)
        client = client_with_azure_registry(storage, FakeHttp({}), credentials)
        with pytest.raises(AppRegDefError, match="needs clientId and clientSecret"):
            client.download_artifact("azure-app:1.0.0", tmp_path / "out.json")

    def test_download_gcp_service_account_uses_an_access_token(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials",
                            lambda self: Credentials(gcp_authorization_token="gcp-token"))
        client = client_with_gcp_registry(storage, http, gcp_credentials())
        result = client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("oauth2accesstoken", "gcp-token")

    def test_download_gcp_service_account_decodes_the_key_and_passes_scopes(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        seen = {}

        def fake_credentials(provider):
            seen["key"] = provider.service_account_key_content
            seen["scopes"] = provider.scopes
            return Credentials(gcp_authorization_token="gcp-token")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_gcp_registry(
            storage, http, gcp_credentials(),
            gcpScopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")
        assert seen["key"] == GCP_SERVICE_ACCOUNT_JSON
        assert seen["scopes"] == ["https://www.googleapis.com/auth/cloud-platform"]

    def test_download_gcp_service_account_accepts_wrapped_base64(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        wrapped = "\n".join(GCP_SERVICE_ACCOUNT_SECRET[i:i + 20]
                            for i in range(0, len(GCP_SERVICE_ACCOUNT_SECRET), 20))
        seen = {}

        def fake_credentials(provider):
            seen["key"] = provider.service_account_key_content
            return Credentials(gcp_authorization_token="gcp-token")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_gcp_registry(storage, http, gcp_credentials(secret=wrapped))
        client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")
        assert seen["key"] == GCP_SERVICE_ACCOUNT_JSON

    def test_download_gcp_service_account_requires_secret(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_gcp_registry(storage, FakeHttp({}), gcp_credentials(secret=None))
        with pytest.raises(AppRegDefError, match="needs secret"):
            client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")

    def test_download_gcp_service_account_rejects_a_non_base64_secret(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_gcp_registry(storage, FakeHttp({}), gcp_credentials(secret="not-base64!!"))
        with pytest.raises(AppRegDefError, match="base64-encoded service account JSON"):
            client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")

    def test_download_gcp_service_account_reuses_cached_auth(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        calls = []

        def fake_credentials(provider):
            calls.append(provider.scopes)
            return Credentials(gcp_authorization_token="gcp-token")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_gcp_registry(storage, http, gcp_credentials())
        client.download_artifact("gcp-app:1.0.0", tmp_path / "one.json")
        client.download_artifact("gcp-app:1.0.0", tmp_path / "two.json")
        assert len(calls) == 1

    def test_download_gcp_federation_uses_an_access_token(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        token_file = tmp_path / "oidc_token.txt"
        token_file.write_text("jwt", encoding="utf-8")
        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials",
                            lambda self: Credentials(gcp_authorization_token="gcp-token"))
        client = client_with_gcp_registry(
            storage, http, gcp_federation_credentials(), auth_method="federation",
            gcpOIDC=gcp_oidc_config(token_file),
        )
        result = client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("oauth2accesstoken", "gcp-token")

    def test_download_gcp_federation_passes_the_file_source_and_overrides(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({GCP_ARTIFACT_URL: FakeResponse(200, b"{}")})
        token_file = tmp_path / "oidc_token.txt"
        token_file.write_text("jwt", encoding="utf-8")
        seen = {}

        def fake_credentials(provider):
            seen["source"] = provider.oidc_credential_source
            seen["audience"] = provider.audience
            seen["subject_token_type"] = provider.subject_token_type
            seen["scopes"] = provider.scopes
            seen["token_url"] = provider.token_url
            return Credentials(gcp_authorization_token="gcp-token")

        monkeypatch.setattr(GcpCredentialsProvider, "get_credentials", fake_credentials)
        client = client_with_gcp_registry(
            storage, http, gcp_federation_credentials(), auth_method="federation",
            gcpOIDC=gcp_oidc_config(
                token_file,
                subjectTokenType="urn:ietf:params:oauth:token-type:id_token",
                scope="scope-a scope-b",
            ),
        )
        client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")
        assert seen["source"] == {"file": str(token_file)}
        assert seen["audience"] == GCP_AUDIENCE
        assert seen["subject_token_type"] == "urn:ietf:params:oauth:token-type:id_token"
        assert seen["scopes"] == ["scope-a", "scope-b"]
        assert seen["token_url"] == GCP_STS_URL

    def test_download_gcp_federation_requires_audience(self, tmp_path):
        storage = copy_storage(tmp_path)
        token_file = tmp_path / "oidc_token.txt"
        token_file.write_text("jwt", encoding="utf-8")
        client = client_with_gcp_registry(
            storage, FakeHttp({}), gcp_federation_credentials(), auth_method="federation",
            gcpOIDC={"URL": GCP_STS_URL, "customParams": [{"oidcTokenPath": str(token_file)}]},
        )
        with pytest.raises(AppRegDefError, match="audience is required"):
            client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")

    def test_download_gcp_federation_requires_token_path(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_gcp_registry(
            storage, FakeHttp({}), gcp_federation_credentials(), auth_method="federation",
            gcpOIDC={"URL": GCP_STS_URL, "customParams": [{"audience": GCP_AUDIENCE}]},
        )
        with pytest.raises(AppRegDefError, match="oidcTokenPath is required"):
            client.download_artifact("gcp-app:1.0.0", tmp_path / "out.json")

    @pytest.mark.parametrize("environment_value", [
        USERPASS_CREDENTIALS_DOCUMENT,
        base64.b64encode(USERPASS_CREDENTIALS_DOCUMENT.encode()).decode(),
        json.dumps(yaml.safe_load(USERPASS_CREDENTIALS_DOCUMENT)),
    ], ids=["plain-yaml", "base64", "json"])
    def test_download_userpass_uses_basic_auth_from_env(self, tmp_path, monkeypatch, environment_value):
        storage = copy_storage(tmp_path)
        monkeypatch.setenv("REGISTRY_CREDENTIALS", environment_value)
        http = FakeHttp({USERPASS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        client = client_with_userpass_registry(storage, http)
        result = client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json")
        assert result.read_bytes() == b"{}"
        assert http.requests[0].headers["authorization"] == basic_authorization("reader", "s3cret")

    def test_download_userpass_uses_the_requested_access_role(self, tmp_path):
        storage = copy_storage(tmp_path)
        http = FakeHttp({USERPASS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = RegistryCredentials({"data": {"userpass-registry": {
            "demo-read": {"username": "reader", "password": "read-secret"},
            "demo-publish": {"username": "publisher", "password": "publish-secret"},
        }}})
        client = client_with_userpass_registry(
            storage, http, credentials=credentials,
            access_roles={"read": "demo-read", "publish": "demo-publish"},
        )
        client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json", access_role="publish")
        assert http.requests[0].headers["authorization"] == basic_authorization("publisher", "publish-secret")

    def test_download_userpass_reports_a_missing_access_role(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = client_with_userpass_registry(storage, FakeHttp({}))
        with pytest.raises(AppRegDefError, match="no accessRoles.publish"):
            client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json", access_role="publish")

    def test_download_userpass_reuses_cached_auth(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        http = FakeHttp({USERPASS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = RegistryCredentials({"data": {"userpass-registry": {"demo-read": {
            "username": "reader", "password": "s3cret",
        }}}})
        calls = []
        original_payload = RegistryCredentials.payload

        def counting_payload(self, registry_name, cred_id):
            calls.append(cred_id)
            return original_payload(self, registry_name, cred_id)

        monkeypatch.setattr(RegistryCredentials, "payload", counting_payload)
        client = client_with_userpass_registry(storage, http, credentials=credentials)
        client.download_artifact("userpass-app:1.0.0", tmp_path / "one.json")
        client.download_artifact("userpass-app:1.0.0", tmp_path / "two.json")
        assert calls == ["demo-read"]

    def test_download_userpass_resolves_secret_references(self, tmp_path):
        storage = copy_storage(tmp_path)
        http = FakeHttp({USERPASS_ARTIFACT_URL: FakeResponse(200, b"{}")})
        credentials = RegistryCredentials(
            {"data": {"userpass-registry": {"demo-read": {
                "username": "ref+vault://secret/data/demo#username",
                "password": "ref+vault://secret/data/demo#password",
            }}}},
            secret_manager=FakeSecretManager({
                "ref+vault://secret/data/demo#username": "reader",
                "ref+vault://secret/data/demo#password": "s3cret",
            }),
        )
        client = client_with_userpass_registry(storage, http, credentials=credentials)
        client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json")
        assert http.requests[0].headers["authorization"] == basic_authorization("reader", "s3cret")

    def test_download_userpass_requires_registry_credentials_env(self, tmp_path, monkeypatch):
        monkeypatch.delenv("REGISTRY_CREDENTIALS", raising=False)
        storage = copy_storage(tmp_path)
        client = client_with_userpass_registry(storage, FakeHttp({}))
        with pytest.raises(AppRegDefError, match="REGISTRY_CREDENTIALS is not set"):
            client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json")

    def test_download_userpass_reports_a_missing_cred_id(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"userpass-registry": {}}})
        client = client_with_userpass_registry(storage, FakeHttp({}), credentials=credentials)
        with pytest.raises(AppRegDefError, match="no credId 'demo-read'"):
            client.download_artifact("userpass-app:1.0.0", tmp_path / "out.json")

    def test_download_reports_every_attempt_when_no_repository_has_the_artifact(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = ("https://example.invalid/maven-releases/com/example/demo-app/"
               "9.9.9/demo-app-9.9.9.json")
        client, http = client_with_responses(storage, {url: FakeResponse(404)})
        with pytest.raises(ArtifactDownloadError) as error:
            client.download_artifact("demo-app:9.9.9", tmp_path / "out.json")
        assert len(error.value.attempts) == 1
        assert url in str(error.value)
        assert "attempt(s)" in str(error.value)
        assert http.calls == [url]

    def test_download_treats_a_401_as_an_authentication_failure(self, tmp_path):
        storage = copy_storage(tmp_path)
        url = DEMO_ARTIFACT_URL
        client, _ = client_with_responses(storage, {url: FakeResponse(401)})
        with pytest.raises(ArtifactDownloadError, match="authentication failed"):
            client.download_artifact("demo-app:1.0.0", tmp_path / "out.json")

    def test_download_reports_a_v1_registry_without_repository_domain_name(self, tmp_path):
        storage = copy_storage(tmp_path)
        LocalDefinitionsRepository(storage).write(
            KIND_REG_DEF, "null-config-registry", v1_regdef_with_nulls("null-config-registry"),
        )
        client, _ = client_with_responses(storage, {})
        client.create_appdef(appdef("null-config-app", registry_name="null-config-registry"))
        with pytest.raises(AppRegDefError, match="repositoryDomainName"):
            client.download_artifact("null-config-app:1.0.0", tmp_path / "out.json")

    def test_download_rejects_a_malformed_appver(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(AppRegDefError, match="Invalid app:version"):
            client.download_artifact("demo-app", tmp_path / "out.json")

    def test_bulk_download_writes_every_artifact(self, tmp_path):
        storage = copy_storage(tmp_path)
        names = ["bulk-one", "bulk-two", "bulk-three"]
        client, http = client_with_responses(storage, {
            artifact_url(name): FakeResponse(200, b"{}") for name in names
        })
        for name in names:
            client.create_appdef(appdef(name))
        report = client.download_artifacts([f"{name}:1.0.0" for name in names], tmp_path / "out")
        assert report.status == BulkDownloadReportStatus.SUCCESS
        assert report.requested_count == 3
        assert report.downloaded_count == 3
        assert [result.appver for result in report.results] == [f"{name}:1.0.0" for name in names]
        assert all(result.status == BulkDownloadStatus.DOWNLOADED for result in report.results)
        for name in names:
            assert (tmp_path / "out" / name / "1.0.0" / "dd.json").read_bytes() == b"{}"
        assert len(http.requests) == 3

    def test_bulk_download_reuses_registry_resolution_and_repositories(self, tmp_path, monkeypatch):
        storage = copy_storage(tmp_path)
        names = ["bulk-a", "bulk-b", "bulk-c"]
        client, _ = client_with_responses(storage, {
            artifact_url("bulk-d"): FakeResponse(200, b"{}"),
            **{artifact_url(name): FakeResponse(200, b"{}") for name in names},
        })
        client.create_regdef(regdef("other-registry"))
        for name in names:
            client.create_appdef(appdef(name))
        client.create_appdef(appdef("bulk-d", registry_name="other-registry"))
        regdef_calls = []
        appdef_calls = []
        original_get_regdef = client.get_regdef
        original_get_appdef = client.get_appdef

        def counting_get_regdef(name):
            regdef_calls.append(name)
            return original_get_regdef(name)

        def counting_get_appdef(name):
            appdef_calls.append(name)
            return original_get_appdef(name)

        candidates_calls = []
        original_candidates = client._downloader._candidates

        def counting_candidates(registry_definition):
            candidates_calls.append(registry_definition.name)
            return original_candidates(registry_definition)

        monkeypatch.setattr(client, "get_regdef", counting_get_regdef)
        monkeypatch.setattr(client, "get_appdef", counting_get_appdef)
        monkeypatch.setattr(client._downloader, "_candidates", counting_candidates)
        client.download_artifacts([f"{name}:1.0.0" for name in names] + ["bulk-d:1.0.0"], tmp_path / "out")
        assert regdef_calls == ["demo-registry", "other-registry"]
        assert appdef_calls == names + ["bulk-d"]
        assert candidates_calls == ["demo-registry", "other-registry"]

    def test_bulk_download_logs_a_report(self, tmp_path, caplog):
        storage = copy_storage(tmp_path)
        client, _ = client_with_responses(storage, {
            artifact_url("bulk-ok"): FakeResponse(200, b"{}"),
            artifact_url("bulk-missing"): FakeResponse(404),
        })
        client.create_appdef(appdef("bulk-ok"))
        client.create_appdef(appdef("bulk-missing"))
        with caplog.at_level(logging.INFO):
            with pytest.raises(BulkDownloadError):
                client.download_artifacts(
                    ["bulk-ok:1.0.0", "bulk-missing:1.0.0", "not-an-appver"], tmp_path / "out",
                    failfast=False,
                )
        report_log = next(
            message for message in (record.getMessage() for record in caplog.records)
            if "## Bulk Download Report ##" in message
        )
        assert "downloaded:" in report_log
        assert "bulk-ok:1.0.0 ->" in report_log
        assert "not found:" in report_log
        assert "bulk-missing:1.0.0" in report_log
        assert "failed:" in report_log
        assert "not-an-appver" in report_log
        assert "3 requested, 1 downloaded, 1 not found, 1 failed, 0 skipped in " in report_log

    def test_bulk_download_report_shows_validation_issues(self, tmp_path, caplog):
        storage = copy_storage(tmp_path)
        (storage / "AppDefs" / "broken-app.yaml").write_text(
            "kind: ApplicationDefinition\nname: broken-app\n", encoding="utf-8")
        client = AppRegDefClient.open_local(storage)
        with caplog.at_level(logging.INFO):
            with pytest.raises(BulkDownloadError):
                client.download_artifacts(["broken-app:1.0.0"], tmp_path / "out", failfast=False)
        report_log = next(
            message for message in (record.getMessage() for record in caplog.records)
            if "## Bulk Download Report ##" in message
        )
        lines = report_log.splitlines()
        failed_index = lines.index("failed:")
        assert lines[failed_index + 1].startswith("  broken-app:1.0.0 -> ")
        assert any(line.startswith("    - [") for line in lines[failed_index + 2:])

    def test_bulk_download_deduplicates_references(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, http = client_with_responses(storage, {artifact_url("bulk-one"): FakeResponse(200, b"{}")})
        client.create_appdef(appdef("bulk-one"))
        report = client.download_artifacts(["bulk-one:1.0.0", "bulk-one:1.0.0"], tmp_path / "out")
        assert report.requested_count == 1
        assert report.downloaded_count == 1
        assert len(http.requests) == 1

    def test_bulk_download_reports_not_found_and_continues(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, http = client_with_responses(storage, {
            artifact_url("bulk-ok"): FakeResponse(200, b"{}"),
            artifact_url("bulk-missing"): FakeResponse(404),
        })
        client.create_appdef(appdef("bulk-ok"))
        client.create_appdef(appdef("bulk-missing"))
        with pytest.raises(BulkDownloadError) as error:
            client.download_artifacts(["bulk-ok:1.0.0", "bulk-missing:1.0.0"], tmp_path / "out")
        report = error.value.report
        statuses = {result.appver: result.status for result in report.results}
        assert report.status == BulkDownloadReportStatus.FAILED
        assert statuses["bulk-ok:1.0.0"] == BulkDownloadStatus.DOWNLOADED
        assert statuses["bulk-missing:1.0.0"] == BulkDownloadStatus.NOT_FOUND
        assert report.downloaded_count == 1
        assert report.not_found_count == 1
        assert len(http.requests) == 2

    def test_bulk_download_reports_a_malformed_reference_and_continues(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, _ = client_with_responses(storage, {artifact_url("bulk-one"): FakeResponse(200, b"{}")})
        client.create_appdef(appdef("bulk-one"))
        with pytest.raises(BulkDownloadError) as error:
            client.download_artifacts(["bulk-one:1.0.0", "not-an-appver"], tmp_path / "out", failfast=False)
        report = error.value.report
        assert report.downloaded_count == 1
        assert report.failed_count == 1
        assert "Invalid app:version" in report.results[1].error

    def test_bulk_download_failfast_stops_and_raises(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, http = client_with_responses(storage, {artifact_url("bulk-one"): FakeResponse(200, b"{}")})
        client.create_appdef(appdef("bulk-one"))
        with pytest.raises(BulkDownloadError) as error:
            client.download_artifacts(["missing-app:1.0.0", "bulk-one:1.0.0"], tmp_path / "out", failfast=True)
        report = error.value.report
        assert report.failed_count == 1
        assert report.skipped_count == 1
        assert report.downloaded_count == 0
        assert http.requests == []

    def test_bulk_download_failfast_stops_after_a_download_failure(self, tmp_path):
        storage = copy_storage(tmp_path)
        client, http = client_with_responses(storage, {
            artifact_url("bulk-missing"): FakeResponse(404),
            artifact_url("bulk-ok"): FakeResponse(200, b"{}"),
        })
        client.create_appdef(appdef("bulk-missing"))
        client.create_appdef(appdef("bulk-ok"))
        with pytest.raises(BulkDownloadError) as error:
            client.download_artifacts(
                ["bulk-missing:1.0.0", "bulk-ok:1.0.0"], tmp_path / "out",
                max_concurrency=1, failfast=True,
            )
        report = error.value.report
        assert report.not_found_count == 1
        assert report.skipped_count == 1
        assert report.downloaded_count == 0
        assert artifact_url("bulk-ok") not in http.calls

    def test_bulk_download_of_no_references_succeeds(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        report = client.download_artifacts([], tmp_path / "out")
        assert report.status == BulkDownloadReportStatus.SUCCESS
        assert report.requested_count == 0

    def test_bulk_download_rejects_a_file_target(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        target = tmp_path / "out.json"
        target.write_text("not a directory", encoding="utf-8")
        with pytest.raises(AppRegDefError, match="must be a directory"):
            client.download_artifacts(["demo-app:1.0.0"], target)
