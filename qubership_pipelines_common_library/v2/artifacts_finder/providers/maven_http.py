from pathlib import Path

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactProvider, ArtifactProviderError, ArtifactSearchResult
from qubership_pipelines_common_library.v2.artifacts_finder.utils.http_auth import registry_auth
from qubership_pipelines_common_library.v2.artifacts_finder.utils.maven_direct_resolver import (
    MavenDirectResolutionMixin,
    MavenDirectResolver,
    RepositoryContentBase,
)


class MavenHttpProvider(MavenDirectResolutionMixin, ArtifactProvider):

    def __init__(self, registry_url: str, username: str = None, password: str = None, token: str = None,
                 repositories: str | list[str] = None, **kwargs):
        """
        Initializes this client to work with any **Maven repository over HTTP**, such as the Maven endpoint of AWS
        CodeArtifact or GCP Artifact Registry, by the standard Maven layout alone: no registry search API is used.

        `repositories` is an ordered list of repository keys (a single key is also accepted); the content base for a
        key is `{registry_url}/{key}`. Without `repositories`, `registry_url` itself is the content base of one
        repository.

        Requests with exact coordinates (a `group_id` and a version without wildcards) are resolved by checking
        Maven-layout download URLs; `-SNAPSHOT` versions are resolved through `maven-metadata.xml`. A miss is an empty
        result. A request without `group_id` or with a version wildcard needs a search API and is refused.

        Authentication is basic with `username` and `password`, or `Bearer` with `token`; passing both `password` and
        `token` is an error.
        """
        super().__init__(**kwargs)
        self.registry_url = registry_url
        self._session.auth = registry_auth(username, password, token)
        self._init_direct_resolution(repositories)

    def download_artifact(self, resource_url: str, local_path: str | Path, **kwargs) -> None:
        return self.generic_download(resource_url=resource_url, local_path=local_path)

    def search_artifacts(self, artifact: Artifact, latest: bool = False, comparer=None,
                         repositories: str | list[str] = None, first_match: bool = False,
                         **kwargs) -> ArtifactSearchResult:
        if not MavenDirectResolver.is_applicable(artifact):
            raise ArtifactProviderError(
                f"Could not find '{artifact.artifact_id}' - a Maven repository over HTTP resolves only "
                "a 'group_id' and a version without wildcards")
        matches = self._get_direct_resolver().resolve_matches(
            artifact, self._content_bases_for(repositories), first_match=first_match)
        return ArtifactSearchResult(matches=matches, method="direct")

    def get_provider_name(self) -> str:
        return "maven_http"

    def _build_content_bases(self, keys: list[str]) -> list[RepositoryContentBase]:
        root = self.registry_url.rstrip("/")
        if not keys:
            return [RepositoryContentBase(url=root)]
        return [RepositoryContentBase(url=f"{root}/{key}", key=key) for key in keys]
