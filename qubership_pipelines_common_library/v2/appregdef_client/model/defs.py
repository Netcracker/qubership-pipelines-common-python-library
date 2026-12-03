import copy

from dataclasses import dataclass, field
from typing import Any

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError


def _field(data: dict, key: str, context: str) -> Any:
    if key not in data:
        raise ValueError(f"{context} is missing the required field '{key}'")
    return data[key]


def _string(data: dict, key: str, context: str) -> str:
    value = _field(data, key, context)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{context}.{key} must be a non-empty string")
    return value


def _mapping(data: dict, key: str, context: str) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{context}.{key} must be a mapping")
    return value


def _list(data: dict, key: str, context: str) -> list:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{context}.{key} must be a list")
    return value


def _custom_params(data: dict, context: str) -> dict[str, str]:
    params = {}
    for item in _list(data, "customParams", context):
        if not isinstance(item, dict):
            raise ValueError(f"{context}.customParams entries must be mappings")
        params.update(item)
    return params


def split_appver(appver: str) -> tuple[str, str]:
    """Split an ``app:version`` reference, requiring both parts."""
    if not isinstance(appver, str) or ":" not in appver:
        raise AppRegDefError(f"Invalid app:version reference '{appver}'")
    name, version = appver.split(":", 1)
    if not name or not version:
        raise AppRegDefError(f"Invalid app:version reference '{appver}'")
    return name, version


_REPOSITORY_KEY_ALIASES = {
    "targetRelease": "release",
    "targetStaging": "staging",
    "targetSnapshot": "snapshot",
}


def normalize_repository_key(key: str) -> str:
    """Return the canonical key for a repository type or v1 field name."""
    return _REPOSITORY_KEY_ALIASES.get(key, key)


@dataclass(frozen=True)
class RepositoryEntry:
    """One repository entry of a registry definition."""

    repository_type: str
    url: str
    repo_name: str | None
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "RepositoryEntry":
        context = "repository"
        return cls(
            repository_type=_string(data, "type", context),
            url=_string(data, "url", context),
            repo_name=data.get("repoName"),
            raw=copy.deepcopy(data),
        )

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class RegistryEntry:
    """The registry configuration for one artifact type."""

    artifact_type: str
    auth_config: str
    repositories: tuple[RepositoryEntry, ...]
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "RegistryEntry":
        context = "registries entry"
        return cls(
            artifact_type=_string(data, "artifactType", context),
            auth_config=_string(data, "authConfig", context),
            repositories=tuple(RepositoryEntry.from_dict(item) for item in _list(data, "repositories", context)),
            raw=copy.deepcopy(data),
        )

    def repository(self, repository_type: str) -> RepositoryEntry | None:
        """Return the repository with the given type, or None."""
        return next((repo for repo in self.repositories if repo.repository_type == repository_type), None)

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class AuthConfig:
    """One named authentication profile of a registry definition."""

    provider: str
    auth_method: str
    base_url: str | None
    aws_service: str | None
    aws_region: str | None
    aws_domain: str | None
    aws_role_session_prefix: str | None
    aws_source_credentials_id: str | None
    azure_service: str | None
    azure_tenant_id: str | None
    azure_organization: str | None
    azure_project: str | None
    azure_oauth2_params: dict[str, str]
    gcp_reg_project: str | None
    gcp_region: str | None
    gcp_scopes: list[str]
    gcp_oidc_url: str | None
    gcp_oidc_params: dict[str, str]
    access_roles: dict[str, str]
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "AuthConfig":
        context = "authConfig"
        gcp_oidc = _mapping(data, "gcpOIDC", context)
        return cls(
            provider=_string(data, "provider", context),
            auth_method=_string(data, "authMethod", context),
            base_url=data.get("baseUrl"),
            aws_service=data.get("awsService"),
            aws_region=data.get("awsRegion"),
            aws_domain=data.get("awsDomain"),
            aws_role_session_prefix=data.get("awsRoleSessionPrefix"),
            aws_source_credentials_id=data.get("awsSourceCredentialsId"),
            azure_service=data.get("azureService"),
            azure_tenant_id=data.get("azureTenantId"),
            azure_organization=data.get("azureOrganization"),
            azure_project=data.get("azureProject"),
            azure_oauth2_params=dict(_mapping(data, "azureOAuth2Params", context)),
            gcp_reg_project=data.get("gcpRegProject"),
            gcp_region=data.get("gcpRegion"),
            gcp_scopes=list(_list(data, "gcpScopes", context)),
            gcp_oidc_url=gcp_oidc.get("URL"),
            gcp_oidc_params=_custom_params(gcp_oidc, "gcpOIDC"),
            access_roles=dict(_mapping(data, "accessRoles", context)),
            raw=copy.deepcopy(data),
        )

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class MavenConfig:
    """The mavenConfig section of a v1 RegistryDefinition."""

    repository_domain_name: str | None
    full_repository_url: str | None
    target_snapshot: str | None
    target_staging: str | None
    target_release: str | None
    snapshot_group: str | None
    release_group: str | None
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "MavenConfig":
        return cls(
            repository_domain_name=data.get("repositoryDomainName"),
            full_repository_url=data.get("fullRepositoryUrl"),
            target_snapshot=data.get("targetSnapshot"),
            target_staging=data.get("targetStaging"),
            target_release=data.get("targetRelease"),
            snapshot_group=data.get("snapshotGroup"),
            release_group=data.get("releaseGroup"),
            raw=copy.deepcopy(data),
        )

    def keyed_repositories(self) -> list[tuple[str, str]]:
        """Return the non-empty repository names with their canonical keys, in schema declaration order."""
        entries = (
            ("targetSnapshot", self.target_snapshot),
            ("targetStaging", self.target_staging),
            ("targetRelease", self.target_release),
            ("snapshotGroup", self.snapshot_group),
            ("releaseGroup", self.release_group),
        )
        return [(normalize_repository_key(key), name) for key, name in entries if name]

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class RegistryDefinition:
    """A RegistryDefinition object, with typed views over its nested sections."""

    name: str
    version: str | None
    credentials_id: str | None
    maven_config: MavenConfig | None
    auth_config: dict[str, AuthConfig]
    registries: tuple[RegistryEntry, ...]
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "RegistryDefinition":
        context = "RegistryDefinition"
        maven_config = data.get("mavenConfig")
        return cls(
            name=_string(data, "name", context),
            version=data.get("version"),
            credentials_id=data.get("credentialsId"),
            maven_config=MavenConfig.from_dict(maven_config) if isinstance(maven_config, dict) else None,
            auth_config={
                name: AuthConfig.from_dict(config)
                for name, config in _mapping(data, "authConfig", context).items()
            },
            registries=tuple(RegistryEntry.from_dict(item) for item in _list(data, "registries", context)),
            raw=copy.deepcopy(data),
        )

    def entry(self, artifact_type: str) -> RegistryEntry | None:
        """Return the registry entry for the given artifact type, or None."""
        return next((item for item in self.registries if item.artifact_type == artifact_type), None)

    def entry_or_raise(self, artifact_type: str) -> RegistryEntry:
        """Return the registry entry for an artifact type, or raise when it is absent."""
        entry = self.entry(artifact_type)
        if entry is None:
            raise AppRegDefError(f"RegistryDefinition '{self.name}' has no '{artifact_type}' registry entry")
        return entry

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class ApplicationDefinition:
    """An ApplicationDefinition object."""

    name: str
    registry_name: str
    group_id: str
    artifact_id: str
    solution_descriptor: bool
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "ApplicationDefinition":
        context = "ApplicationDefinition"
        return cls(
            name=_string(data, "name", context),
            registry_name=_string(data, "registryName", context),
            group_id=_string(data, "groupId", context),
            artifact_id=_string(data, "artifactId", context),
            solution_descriptor=bool(data.get("solutionDescriptor", False)),
            raw=copy.deepcopy(data),
        )

    def to_dict(self) -> dict:
        return copy.deepcopy(self.raw)


@dataclass(frozen=True)
class Application:
    """An ApplicationDefinition joined with the RegistryDefinition it references."""

    name: str
    registry_definition: RegistryDefinition
    application_definition: ApplicationDefinition

    @classmethod
    def join(cls, application_definition: ApplicationDefinition,
             registry_definition: RegistryDefinition) -> "Application":
        return cls(
            name=application_definition.name,
            registry_definition=registry_definition,
            application_definition=application_definition,
        )
