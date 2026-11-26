import asyncio
import logging
import time

from collections.abc import Callable
from pathlib import Path

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.bulk import (
    BulkDownloadError,
    BulkDownloadReport,
    BulkDownloadReportStatus,
    BulkDownloadResult,
    BulkDownloadStatus,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.download import (
    MavenArtifactRequest,
    _PreparedDownload,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import (
    Application,
    RegistryDefinition,
    normalize_repository_key,
    split_appver,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import (
    resolve_directory_path,
    resolve_target_path,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.strategy import (
    RepositoryCandidate,
    RepositoryOrderStrategy,
    select_repositories,
)
from qubership_pipelines_common_library.v2.appregdef_client.utils.auth import RegistryAuthResolver
from qubership_pipelines_common_library.v2.appregdef_client.utils.bulk_report import (
    error_result,
    log_report,
    skipped_result,
)
from qubership_pipelines_common_library.v2.appregdef_client.utils.constants import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_TIMEOUT,
)
from qubership_pipelines_common_library.v2.appregdef_client.utils.probing import download_with_client

logger = logging.getLogger(__name__)


class ArtifactDownloader:
    """Downloads DD or SD JSON artifacts from the repositories of a RegistryDefinition.

    Candidate repositories are tried in the order chosen by the strategy; the first 200 response wins.
    A bulk call shares one HTTP client and limits concurrent downloads.
    """

    def __init__(self, timeout: float = DEFAULT_TIMEOUT, async_transport: httpx.AsyncBaseTransport = None,
                 credentials: RegistryCredentials = None):
        self.timeout = timeout
        self._async_transport = async_transport
        self._auth_resolver = RegistryAuthResolver(credentials)

    def download(self, application: Application, version: str, target: str | Path,
                 access_role: str, strategy: RepositoryOrderStrategy) -> Path:
        """Download the artifact for one application version and return the written path."""
        self._ensure_no_running_loop("download_artifact()")
        application_definition = application.application_definition
        target_path = resolve_target_path(target, application.name, version, application_definition.solution_descriptor)
        prepared = self._prepare(application, version, target_path, access_role, strategy, {})
        return asyncio.run(self._download_single_async(prepared))

    def bulk_download(self, appvers: list[str], target: str | Path, resolve_app: Callable[[str], Application],
                      access_role: str, strategy: RepositoryOrderStrategy,
                      max_concurrency: int = DEFAULT_MAX_CONCURRENCY, failfast: bool = True) -> BulkDownloadReport:
        """Download multiple ``app:version`` artifacts into a target directory.

        Duplicate references are downloaded once. Each artifact is written to
        ``<target>/<app>/<version>/dd.json`` or ``sd.yaml``, chosen by ``solutionDescriptor``.
        With ``failfast`` (the default), the first failure stops new work and in-flight downloads finish; pass
        ``failfast=False`` to attempt every item. If any item does not download, ``BulkDownloadError`` carries the
        report. The call blocks and cannot run inside an event loop.
        """
        if isinstance(appvers, str):
            raise TypeError("appvers must be an iterable of app:version strings, not a single string")
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self._ensure_no_running_loop("download_artifacts()")
        unique = list(dict.fromkeys(appvers))
        target_root = Path(target)
        if target_root.is_file():
            raise AppRegDefError(f"Bulk download target '{target_root}' must be a directory")
        logger.info(f"Downloading {len(unique)} artifact(s) in bulk...")
        started = time.monotonic()
        results = {appver: skipped_result(appver) for appver in unique}
        prepared: list[_PreparedDownload] = []
        resolved_apps: dict[str, Application] = {}
        repository_cache: dict[tuple[str, RepositoryOrderStrategy], list[RepositoryCandidate]] = {}
        aborted = False
        for appver in unique:
            if aborted:
                break
            try:
                app_name, version = split_appver(appver)
                application = resolved_apps.get(app_name)
                if application is None:
                    application = resolve_app(app_name)
                    resolved_apps[app_name] = application
                target_path = resolve_directory_path(target_root, application.name, version, application.application_definition.solution_descriptor)
                prepared.append(self._prepare(application, version, target_path, access_role, strategy, repository_cache))
            except Exception as error:
                results[appver] = error_result(appver, error)
                if failfast:
                    aborted = True
        if not aborted and prepared:
            downloaded = asyncio.run(self._download_multiple_async(prepared, max_concurrency, failfast))
            for item, result in zip(prepared, downloaded):
                results[item.appver] = result
        report = BulkDownloadReport(results=[results[appver] for appver in unique], elapsed_seconds=time.monotonic() - started)
        log_report(report)
        if report.status != BulkDownloadReportStatus.SUCCESS:
            raise BulkDownloadError(report)
        return report

    def _prepare(self, application: Application, version: str, target_path: Path,
                 access_role: str, strategy: RepositoryOrderStrategy,
                 repository_cache: dict[tuple[str, RepositoryOrderStrategy], list[RepositoryCandidate]]) -> _PreparedDownload:
        application_definition = application.application_definition
        reg_def = application.registry_definition
        appver = f"{application.name}:{version}"
        request = MavenArtifactRequest(
            appver=appver,
            version=version,
            group_path=application_definition.group_id.replace(".", "/"),
            artifact_id=application_definition.artifact_id,
        )
        cache_key = (reg_def.name, strategy)
        selected = repository_cache.get(cache_key)
        if selected is None:
            candidates = self._candidates(reg_def)
            if not candidates:
                raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' declares no repositories")
            selected = _dedupe_candidates(select_repositories(candidates, strategy))
            repository_cache[cache_key] = selected
        auth = self._auth_resolver.resolve(reg_def, access_role)
        return _PreparedDownload(appver, request, target_path, selected, auth, strategy)

    @property
    def auth_resolver(self) -> RegistryAuthResolver:
        return self._auth_resolver

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout, follow_redirects=True, transport=self._async_transport)

    async def _download_single_async(self, prepared: _PreparedDownload) -> Path:
        async with self._new_client() as client:
            return await download_with_client(client, prepared)

    async def _download_multiple_async(self, prepared: list[_PreparedDownload], max_concurrency: int, failfast: bool) -> list[BulkDownloadResult]:
        semaphore = asyncio.Semaphore(max_concurrency)
        aborted = False

        async with self._new_client() as client:
            async def run(item: _PreparedDownload):
                nonlocal aborted
                async with semaphore:
                    if aborted:
                        return skipped_result(item.appver)
                    started = time.monotonic()
                    try:
                        path = await download_with_client(client, item)
                        result = BulkDownloadResult(item.appver, BulkDownloadStatus.DOWNLOADED, local_path=path, duration=time.monotonic() - started)
                    except Exception as error:
                        result = error_result(item.appver, error, time.monotonic() - started)
                    if failfast and result.status != BulkDownloadStatus.DOWNLOADED:
                        aborted = True
                    return result

            return await asyncio.gather(*(run(item) for item in prepared))

    @staticmethod
    def _ensure_no_running_loop(operation: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise RuntimeError(f"{operation} cannot be called from a running event loop")

    def _candidates(self, reg_def: RegistryDefinition) -> list[RepositoryCandidate]:
        # V1
        maven_config = reg_def.maven_config
        if maven_config is not None:
            if not maven_config.repository_domain_name:
                raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' has no mavenConfig.repositoryDomainName")
            base = maven_config.repository_domain_name.rstrip("/")
            return [RepositoryCandidate(key, f"{base}/{name}") for key, name in maven_config.keyed_repositories()]

        # V2
        maven_registry = reg_def.entry_or_raise("mavenDD")
        return [RepositoryCandidate(normalize_repository_key(repository.repository_type), repository.url.rstrip("/")) for repository in maven_registry.repositories]


def _dedupe_candidates(candidates: list[RepositoryCandidate]) -> list[RepositoryCandidate]:
    seen = set()
    result = []
    for candidate in candidates:
        if candidate.url not in seen:
            seen.add(candidate.url)
            result.append(candidate)
    return result
