import logging
from dataclasses import dataclass

import requests

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import (
    ArtifactMatch,
    ArtifactProviderError,
    ArtifactSearchResult,
)
from qubership_pipelines_common_library.v2.artifacts_finder.utils.artifact_finder_utils import ArtifactFinderUtils
from qubership_pipelines_common_library.v2.artifacts_finder.utils.http_trace import url_for_log


@dataclass(frozen=True)
class RepositoryContentBase:
    """Maven content base URL of one repository, with its key and an optional alternative base probed after a miss."""

    url: str
    fallback_url: str | None = None
    key: str | None = None


class MavenDirectResolver:
    """Resolves artifact download URLs from Maven repository layout without using registry search APIs."""

    HEAD_UNSUPPORTED_STATUSES = (405, 501)

    def __init__(self, session: requests.Session, timeout=None):
        self._session = session
        self._timeout = timeout

    @staticmethod
    def is_applicable(artifact: Artifact) -> bool:
        return bool(artifact.group_id) and bool(artifact.version) and not artifact.has_version_wildcard()

    def resolve(self, artifact: Artifact, bases: list[RepositoryContentBase]) -> list[str]:
        """Return existing artifact URLs in the order of `bases`, one URL per base at most."""
        return [match.url for match in self.resolve_matches(artifact, bases)]

    def resolve_matches(self, artifact: Artifact, bases: list[RepositoryContentBase]) -> list[ArtifactMatch]:
        """Return one match per base that contains the artifact, in `bases` order."""
        matches = {}
        for base in bases:
            match = self._resolve_in_repository(artifact, base.url, key=base.key)
            if not match and base.fallback_url:
                match = self._resolve_in_repository(artifact, base.fallback_url, key=base.key, reject_html=True, resolve_snapshot=False)
            if match:
                matches.setdefault(match.url, match)
        return list(matches.values())

    def resolve_if_applicable(self, artifact: Artifact, bases: list[RepositoryContentBase]) -> list[str] | None:
        """Return resolved URLs, or None when direct resolution does not apply or finds nothing."""
        matches = self.resolve_matches_if_applicable(artifact, bases)
        return [match.url for match in matches] if matches else None

    def resolve_matches_if_applicable(self, artifact: Artifact, bases: list[RepositoryContentBase]) -> list[ArtifactMatch] | None:
        """Return resolved matches, or None when direct resolution does not apply or finds nothing."""
        if not bases or not self.is_applicable(artifact):
            return None
        return self.resolve_matches(artifact, bases) or None

    def _resolve_in_repository(self, artifact: Artifact, base_url: str, key: str | None = None,
                               reject_html: bool = False, resolve_snapshot: bool = True) -> ArtifactMatch | None:
        artifact_base = f"{base_url.rstrip('/')}/{artifact.group_id.replace('.', '/')}/{artifact.artifact_id}"
        for candidate, resolved_version in self._candidate_urls(artifact, artifact_base, resolve_snapshot):
            if self._exists(candidate, reject_html=reject_html):
                logging.info(f"Found artifact at direct URL: {url_for_log(candidate)}")
                return ArtifactMatch(url=candidate, repository=key, resolved_version=resolved_version)
        return None

    def _candidate_urls(self, artifact: Artifact, artifact_base: str,
                        resolve_snapshot: bool = True) -> list[tuple[str, str | None]]:
        artifact_id, version, extension = artifact.artifact_id, artifact.version, artifact.extension
        if artifact.is_snapshot():
            candidates = []
            if resolve_snapshot:
                resolved_version = self._resolve_snapshot_value(artifact, artifact_base)
                if resolved_version:
                    candidates.append((f"{artifact_base}/{version}/{artifact_id}-{resolved_version}.{extension}", resolved_version))
            candidates.append((f"{artifact_base}/{version}/{artifact_id}-{version}.{extension}", None))
            return candidates
        snapshot_base_version = artifact.snapshot_base_version()
        if snapshot_base_version:
            return [
                (f"{artifact_base}/{snapshot_base_version}-SNAPSHOT/{artifact_id}-{version}.{extension}", None),
                (f"{artifact_base}/{version}/{artifact_id}-{version}.{extension}", None),
            ]
        return [(f"{artifact_base}/{version}/{artifact_id}-{version}.{extension}", None)]

    def _resolve_snapshot_value(self, artifact: Artifact, artifact_base: str) -> str | None:
        base_version = artifact.snapshot_base_version()
        if not base_version:
            return None
        metadata_url = f"{artifact_base}/{artifact.version}/maven-metadata.xml"
        metadata_content = ArtifactFinderUtils.fetch_snapshot_metadata(self._session, metadata_url, self._timeout)
        if metadata_content is None:
            return None
        return ArtifactFinderUtils.resolve_snapshot_version_from_metadata(metadata_content, base_version, artifact.extension)

    def _exists(self, url: str, reject_html: bool = False) -> bool:
        response = None
        try:
            response = self._session.head(url, timeout=self._timeout, allow_redirects=True)
            if response.status_code in self.HEAD_UNSUPPORTED_STATUSES:
                response.close()
                response = self._session.get(url, timeout=self._timeout, allow_redirects=True, stream=True)
            if response.status_code in (401, 403):
                logging.warning(f"Access to '{url_for_log(url)}' returned HTTP {response.status_code}; check the registry credentials")
                return False
            if response.status_code != 200:
                logging.info(f"Artifact is not available at '{url_for_log(url)}': HTTP {response.status_code}")
                return False
            if reject_html and "text/html" in response.headers.get("Content-Type", ""):
                logging.debug(f"Skipping HTML response at '{url_for_log(url)}'")
                return False
            return True
        except requests.RequestException as e:
            logging.warning(f"Could not check '{url_for_log(url)}': {e}")
            return False
        finally:
            if response is not None:
                response.close()


def normalize_repository_keys(repositories: str | list[str] | None) -> list[str]:
    """Return repository keys without surrounding slashes, de-duplicated, preserving the first occurrence."""
    if not repositories:
        return []
    if isinstance(repositories, str):
        repositories = [repositories]
    if not isinstance(repositories, (list, tuple)):
        raise Exception("Artifact 'repositories' must be a repository key or a list of repository keys")
    keys = []
    for key in repositories:
        normalized = key.strip().strip("/") if isinstance(key, str) else ""
        if not normalized:
            raise Exception("Artifact 'repositories' must contain non-empty repository keys")
        keys.append(normalized)
    return ArtifactFinderUtils.deduplicate(keys)


class MavenDirectResolutionMixin:
    """Adds direct Maven URL resolution with one resolver per thread to a provider.

    The provider implements `_build_content_bases(keys)`. The mixin keeps the constructor-level bases and builds
    per-request bases from the caller's repository keys; it assumes the provider supplies `get_session()` and
    `timeout` through `ArtifactProvider`.
    """

    def _init_direct_resolution(self, repositories: str | list[str] | None, registry_url_is_repository: bool = False) -> None:
        keys = normalize_repository_keys(repositories)
        self._registry_url_is_repository = registry_url_is_repository and not keys
        if self._registry_url_is_repository:
            self._content_bases = [RepositoryContentBase(url=self.registry_url.rstrip('/'))]
        else:
            self._content_bases = self._build_content_bases(keys)

    def _build_content_bases(self, keys: list[str]) -> list[RepositoryContentBase]:
        raise NotImplementedError

    def _content_bases_for(self, repositories: str | list[str] | None) -> list[RepositoryContentBase]:
        if repositories is None:
            return self._content_bases
        return self._build_content_bases(normalize_repository_keys(repositories))

    def _get_direct_resolver(self) -> MavenDirectResolver:
        resolver = getattr(self._thread_local, "direct_resolver", None)
        if resolver is None:
            resolver = MavenDirectResolver(self.get_session(), self.timeout)
            self._thread_local.direct_resolver = resolver
        return resolver

    def _registry_url_repository_result(self, artifact: Artifact, repositories: str | list[str] | None) -> ArtifactSearchResult | None:
        """Resolve `artifact` when `registry_url` is one repository, or return None in the other modes.

        A repository URL has no search API under it, so a miss is an empty result, and a request that only search
        can serve - no `group_id` or a version with a wildcard - is refused.
        """
        if not self._registry_url_is_repository:
            return None
        if not MavenDirectResolver.is_applicable(artifact):
            raise ArtifactProviderError(
                f"Could not find '{artifact.artifact_id}' - a registry URL that is a repository resolves only "
                "a 'group_id' and a version without wildcards")
        matches = self._get_direct_resolver().resolve_matches(artifact, self._content_bases_for(repositories))
        return ArtifactSearchResult(matches=matches, method="direct")

    def _resolve_direct_matches(self, artifact: Artifact, repositories: str | list[str] | None) -> list[ArtifactMatch] | None:
        """Resolve exact coordinates in the configured repositories, returning structured matches.

        A miss over configured repositories logs a warning because the caller falls back to a registry-wide search.
        """
        bases = self._content_bases_for(repositories)
        matches = self._get_direct_resolver().resolve_matches_if_applicable(artifact, bases)
        if matches:
            return matches
        if bases and MavenDirectResolver.is_applicable(artifact):
            logging.warning("No direct URL for '%s:%s' in the configured repositories; the search API queries every repository and may return a match from one that was not requested", artifact.artifact_id, artifact.version)
        return None
