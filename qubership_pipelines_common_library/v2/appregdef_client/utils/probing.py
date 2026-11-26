import asyncio
import logging

from pathlib import Path

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.download import (
    MavenArtifactRequest,
    _PreparedDownload,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    ArtifactDownloadError,
    DownloadAttempt,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.strategy import RepositoryCandidate
from qubership_pipelines_common_library.v2.appregdef_client.utils.maven import (
    artifact_urls,
    metadata_url,
    resolve_snapshot_version,
)
from qubership_pipelines_common_library.v2.appregdef_client.utils.transfer import (
    fetch_bytes,
    write_artifact_bytes,
)

logger = logging.getLogger(__name__)


async def download_with_client(client: httpx.AsyncClient, prepared: _PreparedDownload) -> Path:
    """Download one prepared artifact, racing repositories when the strategy is parallel."""
    if prepared.strategy.is_parallel and len(prepared.candidates) > 1:
        return await download_parallel(client, prepared.request, prepared.target_path, prepared.candidates, prepared.auth)
    return await download_sequential(client, prepared.request, prepared.target_path, prepared.candidates, prepared.auth)


async def download_sequential(client: httpx.AsyncClient, request: MavenArtifactRequest,
                              target_path: Path, candidates: list[RepositoryCandidate],
                              auth: httpx.BasicAuth | None) -> Path:
    """Probe the candidates in order and write the first successful response."""
    attempts: list[DownloadAttempt] = []
    for candidate in candidates:
        data = await probe_repository(client, candidate, request, auth, attempts, raise_on_auth=True)
        if data is not None:
            return write_artifact_bytes(target_path, data)
        if auth_failure(attempts):
            raise ArtifactDownloadError(request.appver, attempts, reason="authentication failed")
    raise ArtifactDownloadError(request.appver, attempts)


async def download_parallel(client: httpx.AsyncClient, request: MavenArtifactRequest,
                            target_path: Path, candidates: list[RepositoryCandidate],
                            auth: httpx.BasicAuth | None) -> Path:
    """Probe all candidates at once and write the first successful response."""
    attempts_by_candidate = [[] for _ in candidates]
    tasks = [
        asyncio.create_task(probe_repository(client, candidate, request, auth, candidate_attempts, raise_on_auth=False))
        for candidate, candidate_attempts in zip(candidates, attempts_by_candidate)
    ]
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                if task in done:
                    data = task.result()
                    if data is not None:
                        return write_artifact_bytes(target_path, data)
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    attempts = [attempt for candidate_attempts in attempts_by_candidate for attempt in candidate_attempts]
    reason = "authentication failed" if auth_failure(attempts) else None
    raise ArtifactDownloadError(request.appver, attempts, reason=reason)


async def probe_repository(client: httpx.AsyncClient, candidate: RepositoryCandidate,
                           request: MavenArtifactRequest, auth: httpx.BasicAuth | None,
                           attempts: list[DownloadAttempt], raise_on_auth: bool) -> bytes | None:
    """Return the artifact bytes from one repository, or None when it does not serve them."""
    if request.version.endswith("-SNAPSHOT"):
        url = metadata_url(candidate.url, request)
        content = await fetch_bytes(client, url, attempts, auth)
        if content is None:
            return None
        resolved_version = resolve_snapshot_version(content, request.version.removesuffix("-SNAPSHOT"))
        if resolved_version is None:
            attempts.append(DownloadAttempt(url, error="no json snapshotVersion in metadata"))
            logger.debug("No JSON snapshot version in '%s'", url)
            return None
        logger.debug("Resolved snapshot '%s' for '%s' to '%s'", request.version, request.appver, resolved_version)
        urls = artifact_urls(candidate.url, request, resolved_version)
    else:
        urls = artifact_urls(candidate.url, request)
    for url in urls:
        data = await fetch_bytes(client, url, attempts, auth)
        if data is not None:
            logger.debug("Repository '%s' served '%s' from '%s'", candidate.key, request.appver, url)
            return data
        if raise_on_auth and auth_failure(attempts):
            return None
    return None


def auth_failure(attempts: list[DownloadAttempt]) -> bool:
    """Return whether any attempt failed with an authentication status."""
    return any(attempt.status in (401, 403) for attempt in attempts)
