import logging

import requests

from qubership_pipelines_common_library.v1.execution.exec_command import ExecutionCommand
from qubership_pipelines_common_library.v1.utils.utils_dictionary import UtilsDictionary
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactMatch


class ArtifactProviderFactory:
    @staticmethod
    def create_artifactory_provider(provider_params: dict, common_params: dict):
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.artifactory import ArtifactoryProvider
        provider = ArtifactoryProvider(
            registry_url=provider_params.get("registry_url"),
            username=provider_params.get("username"),
            password=provider_params.get("password"),
            repositories=provider_params.get("repositories"),
            params=common_params,
        )
        return provider

    @staticmethod
    def create_nexus_provider(provider_params: dict, common_params: dict):
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.nexus import NexusProvider
        provider = NexusProvider(
            registry_url=provider_params.get("registry_url"),
            username=provider_params.get("username"),
            password=provider_params.get("password"),
            repositories=provider_params.get("repositories"),
            params=common_params,
        )
        return provider

    @staticmethod
    def create_aws_provider(provider_params: dict, common_params: dict):
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.aws_credentials import AwsCredentialsProvider
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.aws_code_artifact import AwsCodeArtifactProvider

        kwargs = {
            'access_key': provider_params.get("access_key"),
            'secret_key': provider_params.get("secret_key"),
            'region_name': provider_params.get("region_name"),
        }
        auth_type = provider_params.get("auth_type").upper()
        if auth_type == "DIRECT":
            credentials = AwsCredentialsProvider().with_direct_credentials(**kwargs).get_credentials()
        elif auth_type == "ASSUME_ROLE":
            ArtifactProviderFactory._validate_required_fields(
                provider_params, required_fields=["role_arn"],
                provider_name="AWS", auth_type=auth_type
            )
            kwargs["role_arn"] = provider_params.get("role_arn")
            credentials = AwsCredentialsProvider().with_assume_role(**kwargs).get_credentials()
        else:
            raise Exception(f"Unsupported auth type for AWS: {auth_type}")

        provider = AwsCodeArtifactProvider(
            credentials=credentials,
            domain=provider_params.get("domain"),
            repository=provider_params.get("repository"),
            package_format=provider_params.get("package_format", "generic"),
            params=common_params,
        )
        return provider

    @staticmethod
    def create_gcp_provider(provider_params: dict, common_params: dict):
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.gcp_credentials import GcpCredentialsProvider
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.gcp_artifact_registry import GcpArtifactRegistryProvider

        auth_type = provider_params.get("auth_type").upper()
        if auth_type == "SA_KEY":
            if "service_account_key_path" in provider_params:
                credentials = GcpCredentialsProvider().with_service_account_key(
                    service_account_key_path=provider_params.get("service_account_key_path")
                ).get_credentials()
            elif "service_account_key_content" in provider_params:
                credentials = GcpCredentialsProvider().with_service_account_key(
                    service_account_key_content=provider_params.get("service_account_key_content")
                ).get_credentials()
            else:
                ArtifactProviderFactory._validate_required_fields(
                    provider_params, required_fields=["service_account_key_content", "service_account_key_path"],
                    provider_name="GCP", auth_type=auth_type
                )
        elif auth_type == "OIDC_CREDS":
            ArtifactProviderFactory._validate_required_fields(
                provider_params, required_fields=["oidc_credential_source", "audience"],
                provider_name="GCP", auth_type=auth_type
            )
            credentials = GcpCredentialsProvider().with_oidc_creds(
                oidc_credential_source=provider_params.get("oidc_credential_source"),
                audience=provider_params.get("audience"),
            ).get_credentials()
        else:
            raise Exception(f"Unsupported auth type for GCP: {auth_type}")

        provider = GcpArtifactRegistryProvider(
            credentials=credentials,
            project=provider_params.get("project"),
            region_name=provider_params.get("region_name"),
            repository=provider_params.get("repository"),
            params=common_params,
        )
        return provider

    @staticmethod
    def create_azure_provider(provider_params: dict, common_params: dict):
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.azure_credentials import AzureCredentialsProvider
        from qubership_pipelines_common_library.v2.artifacts_finder.providers.azure_artifacts import AzureArtifactsProvider

        auth_type = provider_params.get("auth_type").upper()
        if auth_type == "OAUTH2":
            if custom_auth_data := provider_params.get("custom_auth_data"):
                credentials = AzureCredentialsProvider().with_oauth2_custom_data(
                    tenant_id=provider_params.get("tenant_id"),
                    custom_auth_data=custom_auth_data,
                ).get_credentials()
            else:
                ArtifactProviderFactory._validate_required_fields(
                    provider_params, required_fields=["client_id", "client_secret", "target_resource"],
                    provider_name="Azure", auth_type=auth_type
                )
                credentials = AzureCredentialsProvider().with_oauth2(
                    tenant_id=provider_params.get("tenant_id"),
                    client_id=provider_params.get("client_id"),
                    client_secret=provider_params.get("client_secret"),
                    target_resource=provider_params.get("target_resource"),
                ).get_credentials()
        else:
            raise Exception(f"Unsupported auth type for Azure: {auth_type}")

        provider = AzureArtifactsProvider(
            credentials=credentials,
            organization=provider_params.get("organization"),
            project=provider_params.get("project"),
            feed=provider_params.get("feed"),
            params=common_params,
        )
        return provider

    @staticmethod
    def _validate_required_fields(provider_params: dict, required_fields: list[str], provider_name: str, auth_type: str):
        if missing := UtilsDictionary.check_required_fields(provider_params, required_fields):
            raise Exception(f"Missing fields: {missing} for {provider_name} {auth_type} auth scenario!")


class ArtifactFinderUtils:

    PROVIDERS_CONFIG = {
        "artifactory": {
            "required_fields": ["registry_url"],
            "init_method": ArtifactProviderFactory.create_artifactory_provider
        },
        "nexus": {
            "required_fields": ["registry_url"],
            "init_method": ArtifactProviderFactory.create_nexus_provider
        },
        "aws": {
            "required_fields": ["auth_type", "domain", "repository", "access_key", "secret_key", "region_name"],
            "init_method": ArtifactProviderFactory.create_aws_provider
        },
        "gcp": {
            "required_fields": ["auth_type", "project", "region_name", "repository"],
            "init_method": ArtifactProviderFactory.create_gcp_provider
        },
        "azure": {
            "required_fields": ["auth_type", "organization", "project", "feed", "tenant_id"],
            "init_method": ArtifactProviderFactory.create_azure_provider
        },
    }

    @staticmethod
    def create_artifact_finder_for_command(cmd: ExecutionCommand):
        params = cmd.context.input_param_get("systems.registry")
        provider = None
        if params:
            configured_providers = [name for name in ArtifactFinderUtils.PROVIDERS_CONFIG if name in params]
            if not configured_providers:
                raise Exception("Missing specific provider configuration in 'systems.artifact_finder' section")
            if len(configured_providers) > 1:
                raise Exception(f"Multiple Artifact providers configured: {configured_providers}. Only one is expected.")

            provider_name = configured_providers[0]
            provider_config = ArtifactFinderUtils.PROVIDERS_CONFIG.get(provider_name)
            provider_params = params.get(provider_name) or {}
            common_params = {
                "timeout": cmd.timeout_seconds,
                "verify": cmd.verify,
                "max_retries": provider_params.get("max_retries", 0),
            }
            if missing := UtilsDictionary.check_required_fields(provider_params, provider_config.get("required_fields", [])):
                raise Exception(f"Missing required fields for {provider_name}: {missing}")

            provider = provider_config.get("init_method")(provider_params, common_params)

        from qubership_pipelines_common_library.v2.artifacts_finder.artifact_finder import ArtifactFinder
        return ArtifactFinder(artifact_provider=provider)

    @staticmethod
    def fetch_snapshot_metadata(session, metadata_url: str, timeout) -> bytes | None:
        """Return the body of a repository's `maven-metadata.xml`, or None when the request fails."""
        try:
            response = session.get(metadata_url, timeout=timeout, allow_redirects=True)
        except requests.RequestException as e:
            logging.warning("Could not read snapshot metadata '%s': %s", metadata_url, e)
            return None
        if response.status_code != 200:
            level = logging.DEBUG if response.status_code == 404 else logging.WARNING
            logging.log(level, "Could not read snapshot metadata '%s': HTTP %s", metadata_url, response.status_code)
            return None
        return response.content

    @staticmethod
    def resolve_snapshot_versions(artifact: Artifact, download_urls: list, provider) -> list[str]:
        """Return resolved download URLs; use `resolve_snapshot_matches` to keep repository and version."""
        matches = ArtifactFinderUtils.resolve_snapshot_matches(
            artifact, [ArtifactMatch(url=url) for url in download_urls],
            provider.get_session(), provider.timeout)
        return [match.url for match in matches]

    @staticmethod
    def resolve_snapshot_matches(artifact: Artifact, matches: list[ArtifactMatch],
                                 session, timeout) -> list[ArtifactMatch]:
        """Return matches with SNAPSHOT versions resolved from each repository's `maven-metadata.xml`.

        A repository whose metadata request fails is skipped, and the remaining repositories are still searched.
        """
        base_repositories = {}
        for match in matches:
            base_url = match.url.rsplit("/", maxsplit=1)[0]
            base_repositories.setdefault(base_url, match.repository)

        base_version = artifact.snapshot_base_version()
        result = []
        for base_url, repository in base_repositories.items():
            metadata_url = f"{base_url}/maven-metadata.xml"
            metadata_content = ArtifactFinderUtils.fetch_snapshot_metadata(session, metadata_url, timeout)
            if metadata_content is None:
                continue
            resolved_version = ArtifactFinderUtils.resolve_snapshot_version_from_metadata(metadata_content, base_version, artifact.extension)
            if not resolved_version:
                logging.warning(f"Could not resolve snapshot version in '{metadata_url}'")
                continue
            result.append(ArtifactMatch(
                url=f"{base_url}/{artifact.artifact_id}-{resolved_version}.{artifact.extension}",
                repository=repository,
                resolved_version=resolved_version))
        return result

    @staticmethod
    def resolve_snapshot_version_from_metadata(metadata_content, base_version: str, extension: str,
                                               classifier: str = "") -> str | None:
        """Return the unique snapshot version from version-level `maven-metadata.xml`, or None.

        Uses the `<snapshotVersions>` entry matching `extension` and an empty classifier, and falls back to the
        `<versioning><snapshot>` timestamp and build number.
        """
        import xml.etree.ElementTree as ET
        try:
            metadata_xml = ET.fromstring(metadata_content)
        except ET.ParseError:
            return None
        for node in reversed(metadata_xml.findall(".//snapshotVersions/snapshotVersion")):
            node_classifier = node.findtext("classifier", default="")
            node_extension = node.findtext("extension", default="")
            value = node.findtext("value")
            if node_classifier == classifier and node_extension == extension and value:
                return value
        timestamp = metadata_xml.findtext("./versioning/snapshot/timestamp")
        build_number = metadata_xml.findtext("./versioning/snapshot/buildNumber")
        if timestamp and build_number:
            return f"{base_version}-{timestamp}-{build_number}"
        return None

    @staticmethod
    def extract_group_id_from_artifact_url(artifact_url: str) -> str:
        # Expects Artifactory/Nexus URLs, e.g. "repo-name/...group.../artifact/version/file"
        # Returns unique repo/group identifiers, not actual maven group_id
        # So might return "api-bind.repo-name.com.apache" - and it is expected in related providers
        from urllib.parse import urlparse
        path = urlparse(artifact_url).path
        components = [c for c in path.split("/") if c]
        if len(components) < 4:
            raise ValueError(f"Can't extract group_id from URL: {artifact_url}")
        return ".".join(components[:-3])

    @staticmethod
    def parse_snapshot_timestamp_version(version_str: str) -> tuple | None:
        return Artifact.parse_timestamped_version(version_str)

    @staticmethod
    def extract_metadata_snapshot_timestamp(metadata_content: str) -> str:
        import xml.etree.ElementTree as ET
        metadata_xml = ET.fromstring(metadata_content)
        timestamp = metadata_xml.findall("./versioning/snapshot/timestamp")[0].text
        build_number = metadata_xml.findall("./versioning/snapshot/buildNumber")[0].text
        return f"{timestamp}-{build_number}"

    @staticmethod
    def wildcard_to_regex(pattern: str):
        import re
        return re.compile(".*".join(re.escape(part) for part in pattern.split("*")))

    @staticmethod
    def select_latest(candidates: list[tuple], comparer=None):
        # candidates: (comparable_version_string, payload) pairs. Returns the payload whose version compares greatest
        import functools
        if not candidates:
            return None
        if comparer is None:
            raise Exception("comparer cannot be None!")
        return max(candidates, key=functools.cmp_to_key(lambda a, b: comparer.compare(a[0], b[0])))[1]

    @staticmethod
    def select_latest_match(matches: list[ArtifactMatch], comparer=None) -> ArtifactMatch | None:
        return ArtifactFinderUtils.select_latest([(match.url.rsplit("/", 1)[-1], match) for match in matches], comparer)

    @staticmethod
    def deduplicate(items: list) -> list:
        return list(dict.fromkeys(items))
