from qubership_pipelines_common_library.v2.appregdef_client.model.defs import (
    AuthConfig,
    RegistryDefinition,
    RegistryEntry,
    RepositoryEntry,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError
from qubership_pipelines_common_library.v2.appregdef_client.utils.auth import RegistryAuthResolver

SUPPORTED_PROVIDERS = ("artifactory", "nexus", "aws", "gcp", "azure")
HTTP_PROVIDERS = ("artifactory", "nexus")


def build_provider(reg_def: RegistryDefinition, artifact_type: str, access_role: str, auth_resolver: RegistryAuthResolver):
    """Build an artifacts_finder provider from a v2 RegistryDefinition."""
    if reg_def.maven_config is not None:
        raise AppRegDefError("Provider creation supports v2 RegistryDefinitions only")
    entry = reg_def.entry_or_raise(artifact_type)
    auth_config = reg_def.auth_config.get(entry.auth_config)
    if auth_config is None:
        raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' references unknown auth config '{entry.auth_config}'")
    if auth_config.provider not in SUPPORTED_PROVIDERS:
        raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses provider '{auth_config.provider}'; supported providers are {', '.join(SUPPORTED_PROVIDERS)}")
    if auth_config.provider in HTTP_PROVIDERS:
        return _http_provider(reg_def, auth_config, entry, access_role, auth_resolver)
    return _cloud_provider(reg_def, artifact_type, auth_config, entry, access_role, auth_resolver)


def _http_provider(reg_def: RegistryDefinition, auth_config: AuthConfig, entry: RegistryEntry,
                   access_role: str, auth_resolver: RegistryAuthResolver):
    if not auth_config.base_url:
        raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{entry.auth_config}' needs baseUrl")
    repositories = _repository_names(entry)
    username, password = _http_credentials(reg_def, auth_config, entry, access_role, auth_resolver)
    provider_class = _http_provider_class(auth_config.provider)
    return provider_class(registry_url=auth_config.base_url, username=username, password=password, repositories=repositories)


def _cloud_provider(reg_def: RegistryDefinition, artifact_type: str, auth_config: AuthConfig,
                    entry: RegistryEntry, access_role: str, auth_resolver: RegistryAuthResolver):
    if auth_config.auth_method == "anonymous":
        raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{entry.auth_config}' uses anonymous access; cloud providers require credentials")
    _require_cloud_identifiers(reg_def, auth_config, entry)
    repository = _first_repository_name(entry)
    credentials = auth_resolver.credentials_object(reg_def, auth_config, entry.auth_config, access_role)

    if auth_config.provider == "aws":
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.aws_code_artifact import AwsCodeArtifactProvider
        return AwsCodeArtifactProvider(credentials=credentials, domain=auth_config.aws_domain,
                                       repository=repository, package_format=_package_format(artifact_type))
    if auth_config.provider == "gcp":
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.gcp_artifact_registry import GcpArtifactRegistryProvider
        return GcpArtifactRegistryProvider(credentials=credentials, project=auth_config.gcp_reg_project,
                                           region_name=auth_config.gcp_region, repository=repository)
    if auth_config.provider == "azure":
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.azure_artifacts import AzureArtifactsProvider
        return AzureArtifactsProvider(credentials=credentials, organization=auth_config.azure_organization,
                                      project=auth_config.azure_project, feed=repository)
    return None


def _require_cloud_identifiers(reg_def: RegistryDefinition, auth_config: AuthConfig,
                               entry: RegistryEntry) -> None:
    if auth_config.provider == "gcp":
        fields = (("gcpRegProject", auth_config.gcp_reg_project), ("gcpRegion", auth_config.gcp_region))
    elif auth_config.provider == "azure":
        fields = (("azureOrganization", auth_config.azure_organization), ("azureProject", auth_config.azure_project))
    else:
        return
    for field_name, value in fields:
        if not value:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{entry.auth_config}' needs {field_name} for provider creation")


def _http_credentials(reg_def: RegistryDefinition, auth_config: AuthConfig, entry: RegistryEntry,
                      access_role: str, auth_resolver: RegistryAuthResolver) -> tuple[str | None, str | None]:
    if auth_config.auth_method == "anonymous":
        return None, None
    if auth_config.auth_method != "userPass":
        raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{entry.auth_config}' uses authMethod '{auth_config.auth_method}'; supported auth methods are anonymous and userPass")
    return auth_resolver.user_pass_credentials(reg_def, auth_config, entry.auth_config, access_role)


def _http_provider_class(provider: str):
    if provider == "nexus":
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.nexus import NexusProvider
        return NexusProvider
    if provider == "artifactory":
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.artifactory import ArtifactoryProvider
        return ArtifactoryProvider
    return None


def _repository_names(entry: RegistryEntry) -> list[str]:
    return list(dict.fromkeys(_repo_name(entry, repository) for repository in entry.repositories))


def _first_repository_name(entry: RegistryEntry) -> str:
    if not entry.repositories:
        raise AppRegDefError(f"Registry entry '{entry.artifact_type}' declares no repositories")
    return _repo_name(entry, entry.repositories[0])


def _repo_name(entry: RegistryEntry, repository: RepositoryEntry) -> str:
    if not repository.repo_name:
        raise AppRegDefError(f"Registry entry '{entry.artifact_type}' repository '{repository.url}' needs repoName")
    return repository.repo_name


def _package_format(artifact_type: str) -> str:
    return "maven" if artifact_type in ("maven", "mavenDD") else "generic"
