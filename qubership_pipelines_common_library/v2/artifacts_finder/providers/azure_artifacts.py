import logging

import requests

from pathlib import Path
from urllib.parse import unquote, urlparse
from requests.auth import HTTPBasicAuth
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactMatch, ArtifactProvider, ArtifactProviderError, ArtifactSearchResult
from qubership_pipelines_common_library.v2.artifacts_finder.model.credentials import Credentials
from qubership_pipelines_common_library.v2.artifacts_finder.utils.artifact_finder_utils import ArtifactFinderUtils


class AzureArtifactsProvider(ArtifactProvider):

    def __init__(self, credentials: Credentials, organization: str, project: str, feed: str, **kwargs):
        """
        Initializes this client to work with **Azure Artifacts** for generic artifacts.
        Requires `Credentials` provided by `AzureCredentialsProvider`.

        This provider supports resolving `-SNAPSHOT` artifacts into latest version (in maven-format feeds)
        and searching for versions with asterisk-wildcards.
        """
        super().__init__(**kwargs)
        self._credentials = credentials
        self._session.auth = HTTPBasicAuth("", self._credentials.access_token)
        self.organization = organization
        self.project = project
        self.feed = feed

    def download_artifact(self, resource_url: str, local_path: str | Path, **kwargs) -> None:
        return self.generic_download(resource_url=resource_url, local_path=local_path)

    def get_resource_filename(self, resource_url: str) -> str:
        path = urlparse(resource_url).path.rstrip("/")
        segments = path.split("/")
        if len(segments) > 1 and segments[-1] == "content":
            return unquote(segments[-2])
        return super().get_resource_filename(resource_url)

    def search_artifacts(self, artifact: Artifact, latest: bool = False, comparer=None, **kwargs) -> ArtifactSearchResult:
        if artifact.has_version_wildcard():
            return ArtifactSearchResult(matches=[ArtifactMatch(url=url, repository=self.feed) for url in self._search_wildcard_versions(artifact, latest=latest, comparer=comparer)])

        acceptable_versions = [artifact.version]
        if artifact.is_timestamped_snapshot():
            acceptable_versions.append(f"{artifact.snapshot_base_version()}-SNAPSHOT")

        matches = []
        for feed_pkg in self._search_packages(artifact):
            pkg_links = feed_pkg.get("_links", {})
            # Filter by acceptable versions (stores snapshot versions literally: "5.0.0-SNAPSHOT")
            feed_version = [
                f for f in self._list_package_versions(pkg_links)
                if f.get("protocolMetadata", {}).get("data", {}).get("version") in acceptable_versions
            ]
            if not feed_version:
                continue
            filtered_feed_version = feed_version[0]

            if artifact.is_snapshot():
                target_file = self._resolve_snapshot_file(filtered_feed_version, artifact)
                resolved_version = self._snapshot_file_version(target_file, artifact)
            else:
                target_file = self._select_release_file(filtered_feed_version, artifact)
                resolved_version = None
            if not target_file:
                continue

            url = self._build_download_url(pkg_links, filtered_feed_version, target_file.get("name"))
            matches.append(ArtifactMatch(url=url, repository=self.feed, resolved_version=resolved_version))

        return ArtifactSearchResult(matches=matches)

    def get_provider_name(self) -> str:
        return "azure_artifacts"

    def _search_wildcard_versions(self, artifact: Artifact, latest: bool = False, comparer=None) -> list[str]:
        # no server-side version wildcard support -> filter client-side
        version_pattern = ArtifactFinderUtils.wildcard_to_regex(artifact.version)
        candidates = []
        for feed_pkg in self._search_packages(artifact):
            pkg_links = feed_pkg.get("_links", {})
            for version_entry in self._list_package_versions(pkg_links):
                version = version_entry.get("protocolMetadata", {}).get("data", {}).get("version", "")
                if not version_pattern.fullmatch(version):
                    continue
                target_file = self._select_release_file(version_entry, artifact)
                if not target_file:
                    continue
                candidates.append((version, self._build_download_url(pkg_links, version_entry, target_file.get("name"))))

        if latest:
            latest_url = ArtifactFinderUtils.select_latest(candidates, comparer)
            return [latest_url] if latest_url else []
        return [url for _, url in candidates]

    def _search_packages(self, artifact: Artifact) -> list[dict]:
        # Search all packages with matching artifact_id
        feeds_search_url = f"https://feeds.dev.azure.com/{self.organization}/{self.project}/_apis/packaging/feeds/{self.feed}/packages"
        name_query = f"{artifact.group_id}:{artifact.artifact_id}" if artifact.group_id else artifact.artifact_id
        feed_search_params = {
            "includeAllVersions": "false",
            "packageNameQuery": name_query,
            "protocolType": "maven",
            "api-version": "7.1",
        }
        try:
            feeds_response = self.get_session().get(url=feeds_search_url, params=feed_search_params, timeout=self.timeout)
        except requests.RequestException as e:
            raise Exception(f"Could not find '{artifact.artifact_id}' - {self._describe_request_error(e, 'GET', feeds_search_url, feed_search_params)}") from e
        if feeds_response.status_code != 200:
            raise ArtifactProviderError(f"Could not find '{artifact.artifact_id}' - {self._describe_http_response(feeds_response, 'GET', feeds_search_url, feed_search_params)}", status_code=feeds_response.status_code)
        feeds_response_json = feeds_response.json()
        logging.debug(f"Feeds search response: {feeds_response_json}")
        packages = feeds_response_json.get("value", [])
        if not packages:
            logging.warning("No packages were found.")
        elif len(packages) > 1:
            logging.debug(f"Found multiple packages (groups) for '{artifact.artifact_id}', processing all")
        return packages

    def _list_package_versions(self, pkg_links: dict) -> list[dict]:
        pkg_versions_url = pkg_links.get("versions", {}).get("href", "")
        if not pkg_versions_url:
            return []
        params = {"isDeleted": "false"}
        try:
            response = self.get_session().get(url=pkg_versions_url, params=params, timeout=self.timeout)
        except requests.RequestException as e:
            logging.warning(f"Skipping package, versions request failed: {self._describe_request_error(e, 'GET', pkg_versions_url, params)}")
            return []
        if response.status_code != 200:
            logging.warning(f"Skipping package, versions request failed: {self._describe_http_response(response, 'GET', pkg_versions_url, params)}")
            return []
        return response.json().get("value", [])

    @staticmethod
    def _select_release_file(version_entry: dict, artifact: Artifact) -> dict | None:
        for f in version_entry.get("files") or []:
            name = f.get("name", "")
            if name.startswith(f"{artifact.artifact_id}-") and name.endswith(f".{artifact.extension}"):
                return f
        return None

    @staticmethod
    def _resolve_snapshot_file(version_entry: dict, artifact: Artifact) -> dict | None:
        base_version = artifact.version.removesuffix("-SNAPSHOT")
        candidate_files = []
        for f in version_entry.get("files") or []:
            name = f.get("name", "")
            if not name.startswith(f"{artifact.artifact_id}-") or not name.endswith(f".{artifact.extension}"):
                continue
            version_part = name.removeprefix(f"{artifact.artifact_id}-").removesuffix(f".{artifact.extension}")
            parsed = ArtifactFinderUtils.parse_snapshot_timestamp_version(version_part)
            if parsed and parsed[0] == base_version:
                candidate_files.append((parsed[1], parsed[2], f))
        if not candidate_files:
            logging.warning("No snapshot files found.")
            return None
        candidate_files.sort(key=lambda x: (x[0], x[1]), reverse=True)
        target_file = candidate_files[0][2]
        logging.debug(f"Resolved SNAPSHOT version '{artifact.version}' -> '{target_file.get('name')}'")
        return target_file

    @staticmethod
    def _snapshot_file_version(target_file: dict | None, artifact: Artifact) -> str | None:
        if not target_file:
            return None
        name = target_file.get("name", "")
        if not name.startswith(f"{artifact.artifact_id}-") or not name.endswith(f".{artifact.extension}"):
            return None
        return name.removeprefix(f"{artifact.artifact_id}-").removesuffix(f".{artifact.extension}")

    def _build_download_url(self, pkg_links: dict, version_entry: dict, file_name: str) -> str:
        feed_id = pkg_links.get("feed").get("href").split("/")[-1]
        data = version_entry.get("protocolMetadata", {}).get("data", {})
        group_id = data.get("groupId")
        artifact_id = data.get("artifactId")
        feed_version = version_entry.get("version")
        return (
            f"https://pkgs.dev.azure.com/{self.organization}/{self.project}/_apis/packaging/feeds/{feed_id}/maven/"
            f"{group_id}/{artifact_id}/{feed_version}/{file_name}/content"
            f"?api-version=7.1-preview.1"
        )
