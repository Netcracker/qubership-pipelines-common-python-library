import asyncio
import base64
import shutil

from pathlib import Path

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.client import AppRegDefClient
from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import RegistryDefinition
from qubership_pipelines_common_library.v2.appregdef_client.utils.downloader import ArtifactDownloader
from qubership_pipelines_common_library.v2.appregdef_client.utils.repository import LocalDefinitionsRepository

FIXTURES = Path(__file__).parent / "fixtures" / "storage"


def copy_storage(tmp_path: Path) -> Path:
    target = tmp_path / "storage"
    shutil.copytree(FIXTURES, target)
    return target


def appdef(name: str, registry_name: str = "demo-registry") -> dict:
    return {
        "kind": "ApplicationDefinition",
        "name": name,
        "registryName": registry_name,
        "groupId": "com.example",
        "artifactId": name,
        "supportParallelDeploy": False,
        "solutionDescriptor": False,
        "deployParameters": {},
        "technicalConfigurationParameters": {},
    }


def regdef(name: str = "new-registry", auth_ref: str = "demo-auth",
           repositories: list[dict] = None, auth_method: str = "anonymous",
           access_roles: dict = None) -> dict:
    auth_config = {"provider": "artifactory", "authMethod": auth_method}
    if access_roles is not None:
        auth_config["accessRoles"] = access_roles
    return {
        "kind": "RegistryDefinition",
        "version": "v2",
        "name": name,
        "authConfig": {
            "demo-auth": auth_config,
        },
        "registries": [
            {
                "artifactType": "mavenDD",
                "authConfig": auth_ref,
                "repositories": repositories or [
                    {"type": "release", "url": "https://example.invalid/maven-releases"},
                ],
            },
        ],
    }


class FakeResponse:
    def __init__(self, status_code: int, content: bytes = b""):
        self.status_code = status_code
        self.content = content


class FakeHttp(httpx.AsyncBaseTransport):
    def __init__(self, responses: dict, delays: dict = None):
        self.responses = responses
        self.delays = delays or {}
        self.requests = []

    @property
    def calls(self) -> list[str]:
        return [str(request.url) for request in self.requests]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(request)
        delay = self.delays.get(url)
        if delay:
            await asyncio.sleep(delay)
        if url not in self.responses:
            raise AssertionError(f"Unexpected URL requested: {url}")
        response = self.responses[url]
        return httpx.Response(response.status_code, content=response.content, request=request)


def basic_authorization(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {token}"


class FakeSecretManager:
    def __init__(self, values: dict):
        self.values = values

    def read_secret(self, path: str):
        return self.values.get(path)


class FakeCloudProvider:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def client_with_transport(storage: Path, async_transport: httpx.AsyncBaseTransport = None,
                          credentials: RegistryCredentials = None) -> AppRegDefClient:
    return AppRegDefClient(
        LocalDefinitionsRepository(storage),
        downloader=ArtifactDownloader(async_transport=async_transport, credentials=credentials),
    )


def client_with_responses(storage: Path, responses: dict,
                          credentials: RegistryCredentials = None) -> tuple[AppRegDefClient, FakeHttp]:
    http = FakeHttp(responses)
    return client_with_transport(storage, async_transport=http, credentials=credentials), http


def artifact_url(app_name: str, version: str = "1.0.0") -> str:
    return (f"https://example.invalid/maven-releases/com/example/{app_name}/"
            f"{version}/{app_name}-{version}.json")


DEMO_ARTIFACT_URL = artifact_url("demo-app")
AWS_ARTIFACT_URL = artifact_url("aws-app")
AZURE_ARTIFACT_URL = artifact_url("azure-app")
GCP_ARTIFACT_URL = artifact_url("gcp-app")
USERPASS_ARTIFACT_URL = artifact_url("userpass-app")


PARALLEL_SNAPSHOT_BASE = "https://example.invalid/maven-snapshots"
PARALLEL_RELEASE_BASE = "https://example.invalid/maven-releases"
PARALLEL_SNAPSHOT_URL = (f"{PARALLEL_SNAPSHOT_BASE}/com/example/parallel-app/"
                         "1.0.0/parallel-app-1.0.0.json")
PARALLEL_RELEASE_URL = (f"{PARALLEL_RELEASE_BASE}/com/example/parallel-app/"
                        "1.0.0/parallel-app-1.0.0.json")


def client_with_userpass_registry(storage: Path, http: FakeHttp,
                                  credentials: RegistryCredentials = None,
                                  access_roles: dict = None) -> AppRegDefClient:
    client = client_with_transport(storage, async_transport=http, credentials=credentials)
    client.create_regdef(regdef("userpass-registry", auth_method="userPass",
                                access_roles=access_roles or {"read": "demo-read"}))
    client.create_appdef(appdef("userpass-app", registry_name="userpass-registry"))
    return client


def client_with_two_repositories(storage: Path, http: FakeHttp,
                                 registry_name: str, app_name: str) -> AppRegDefClient:
    client = client_with_transport(storage, async_transport=http)
    client.create_regdef(regdef(registry_name, repositories=[
        {"type": "snapshot", "url": PARALLEL_SNAPSHOT_BASE},
        {"type": "release", "url": PARALLEL_RELEASE_BASE},
    ]))
    client.create_appdef(appdef(app_name, registry_name=registry_name))
    return client


def client_with_parallel_registry(storage: Path, http: FakeHttp) -> AppRegDefClient:
    return client_with_two_repositories(storage, http, "parallel-registry", "parallel-app")


def _client_with_cloud_registry(storage: Path, http: FakeHttp, credentials: RegistryCredentials,
                                registry_name: str, app_name: str, auth_method: str, cred_id: str,
                                provider_fields: dict, repositories: list[dict] = None,
                                remove_fields: tuple[str, ...] = (), **auth_overrides) -> AppRegDefClient:
    data = regdef(registry_name, auth_method=auth_method, access_roles={"read": cred_id},
                  repositories=repositories)
    auth = data["authConfig"]["demo-auth"]
    auth.update(provider_fields)
    auth.update(auth_overrides)
    for field in remove_fields:
        auth.pop(field, None)
    client = client_with_transport(storage, async_transport=http, credentials=credentials)
    client.create_regdef(data)
    client.create_appdef(appdef(app_name, registry_name=registry_name))
    return client


def client_with_aws_registry(storage: Path, http: FakeHttp, credentials: RegistryCredentials,
                             auth_method: str = "secret", remove_fields: tuple[str, ...] = (),
                             repositories: list[dict] = None, **auth_overrides) -> AppRegDefClient:
    cred_id = "aws-role" if auth_method == "assumeRole" else "aws-read"
    return _client_with_cloud_registry(
        storage, http, credentials, "aws-registry", "aws-app", auth_method, cred_id,
        {"provider": "aws", "awsService": "codeArtifact", "awsRegion": "eu-west-1", "awsDomain": "my-domain"},
        repositories=repositories, remove_fields=remove_fields, **auth_overrides)


def client_with_azure_registry(storage: Path, http: FakeHttp, credentials: RegistryCredentials,
                               remove_fields: tuple[str, ...] = (),
                               **auth_overrides) -> AppRegDefClient:
    return _client_with_cloud_registry(
        storage, http, credentials, "azure-registry", "azure-app", "oauth2", "azure-read",
        AZURE_AUTH_CONFIG, remove_fields=remove_fields, **auth_overrides)


def azure_credentials(client_id: str = "client-id",
                      client_secret: str | None = "client-secret") -> RegistryCredentials:
    payload = {"clientId": client_id}
    if client_secret is not None:
        payload["clientSecret"] = client_secret
    return RegistryCredentials({"data": {"azure-registry": {"azure-read": payload}}})


def client_with_gcp_registry(storage: Path, http: FakeHttp, credentials: RegistryCredentials,
                             auth_method: str = "serviceAccount", remove_fields: tuple[str, ...] = (),
                             repositories: list[dict] = None, **auth_overrides) -> AppRegDefClient:
    return _client_with_cloud_registry(
        storage, http, credentials, "gcp-registry", "gcp-app", auth_method, "gcp-read",
        {"provider": "gcp"}, repositories=repositories, remove_fields=remove_fields, **auth_overrides)


GCP_SERVICE_ACCOUNT_JSON = '{"type": "service_account", "project_id": "demo"}'
GCP_SERVICE_ACCOUNT_SECRET = base64.b64encode(GCP_SERVICE_ACCOUNT_JSON.encode()).decode()


def gcp_credentials(secret: str | None = GCP_SERVICE_ACCOUNT_SECRET) -> RegistryCredentials:
    payload = {} if secret is None else {"secret": secret}
    return RegistryCredentials({"data": {"gcp-registry": {"gcp-read": payload}}})


GCP_AUDIENCE = ("//iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/"
                "pool/providers/github")
GCP_STS_URL = "https://sts.googleapis.com/v1/token"


def gcp_federation_credentials() -> RegistryCredentials:
    return RegistryCredentials({"data": {"gcp-registry": {"gcp-read": {}}}})


def gcp_oidc_config(token_path: Path, **params) -> dict:
    custom = {"audience": GCP_AUDIENCE, "oidcTokenPath": str(token_path)}
    custom.update(params)
    return {"URL": GCP_STS_URL, "customParams": [{key: value} for key, value in custom.items()]}


AWS_RELEASE_REPOSITORY = {
    "type": "release",
    "url": "https://my-domain.d.codeartifact.eu-west-1.amazonaws.com/maven/maven-releases/",
    "repoName": "maven-releases",
}
AWS_SNAPSHOT_REPOSITORY = {
    "type": "snapshot",
    "url": "https://my-domain.d.codeartifact.eu-west-1.amazonaws.com/maven/maven-snapshots/",
    "repoName": "maven-snapshots",
}
AWS_REPOSITORIES = [AWS_RELEASE_REPOSITORY, AWS_SNAPSHOT_REPOSITORY]
GCP_RELEASE_REPOSITORY = {
    "type": "release",
    "url": "https://europe-west1-maven.pkg.dev/demo-project/maven-releases/",
    "repoName": "maven-releases",
}
GCP_SNAPSHOT_REPOSITORY = {
    "type": "snapshot",
    "url": "https://europe-west1-maven.pkg.dev/demo-project/maven-snapshots/",
    "repoName": "maven-snapshots",
}
GCP_REPOSITORIES = [GCP_RELEASE_REPOSITORY, GCP_SNAPSHOT_REPOSITORY]
AZURE_RELEASE_REPOSITORY = {
    "type": "release",
    "url": "https://pkgs.dev.azure.com/org/project/_packaging/feed-one/maven/v1",
    "repoName": "feed-one",
}
AZURE_SNAPSHOT_REPOSITORY = {
    "type": "snapshot",
    "url": "https://pkgs.dev.azure.com/org/project/_packaging/feed-two/maven/v1",
    "repoName": "feed-two",
}
AZURE_REPOSITORIES = [AZURE_RELEASE_REPOSITORY, AZURE_SNAPSHOT_REPOSITORY]
AZURE_AUTH_CONFIG = {"provider": "azure", "azureService": "artifacts", "azureTenantId": "tenant-id"}


def azure_registry_definition(**overrides) -> RegistryDefinition:
    data = regdef("azure-registry", auth_method="oauth2", access_roles={"read": "azure-read"},
                  repositories=AZURE_REPOSITORIES)
    auth = data["authConfig"]["demo-auth"]
    auth.update(AZURE_AUTH_CONFIG)
    auth.update({"azureOrganization": "org", "azureProject": "project"})
    for field, value in overrides.items():
        if value is None:
            auth.pop(field, None)
        else:
            auth[field] = value
    return RegistryDefinition.from_dict(data)


SNAPSHOT_METADATA = (
    b"<metadata><versioning><snapshotVersions><snapshotVersion>"
    b"<classifier></classifier><extension>json</extension>"
    b"<value>1.0.0-20240101.010101-1</value>"
    b"</snapshotVersion></snapshotVersions></versioning></metadata>"
)


def v1_regdef_with_credentials(name: str, credentials_id: str) -> dict:
    data = v1_regdef_with_nulls(name)
    data["credentialsId"] = credentials_id
    data["mavenConfig"]["repositoryDomainName"] = "https://nexus.example.invalid/repository"
    data["mavenConfig"]["targetRelease"] = "maven-releases"
    return data


def v1_regdef_with_nulls(name: str) -> dict:
    return {
        "name": name,
        "credentialsId": "",
        "mavenConfig": {
            "repositoryDomainName": None,
            "fullRepositoryUrl": None,
            "targetSnapshot": None,
            "targetStaging": None,
            "targetRelease": None,
            "snapshotGroup": None,
            "releaseGroup": None,
        },
        "dockerConfig": {
            "snapshotUri": None,
            "stagingUri": None,
            "releaseUri": None,
            "groupUri": None,
            "snapshotRepoName": None,
            "stagingRepoName": None,
            "releaseRepoName": None,
            "groupName": None,
        },
    }
