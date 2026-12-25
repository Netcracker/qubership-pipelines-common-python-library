import asyncio
import logging
import os
import threading
import time
import uuid

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactMatch, ArtifactProvider, ArtifactProviderError
from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_request import ArtifactRequest
from qubership_pipelines_common_library.v2.artifacts_finder.model.bulk_download_report import (
    BulkArtifactDownloadError,
    BulkDownloadReport,
    BulkDownloadReportStatus,
    BulkDownloadResult,
    BulkDownloadStatus,
)
from qubership_pipelines_common_library.v2.artifacts_finder.providers.multi_artifact_provider import MultiArtifactProvider
from qubership_pipelines_common_library.v2.artifacts_finder.utils.http_trace import url_for_log
from qubership_pipelines_common_library.v2.artifacts_finder.utils.maven_direct_resolver import normalize_repository_keys

SKIPPED_ERROR = "Skipped because an earlier artifact failed"
NOT_FOUND_ERROR = "No matching artifacts found"


@dataclass
class _ProviderFailures:
    unavailable: dict[ArtifactProvider, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, provider: ArtifactProvider, error: Exception) -> None:
        reason = _unavailable_reason(error)
        if reason is not None:
            with self.lock:
                self.unavailable.setdefault(provider, reason)

    def reason(self, provider: ArtifactProvider) -> str | None:
        with self.lock:
            return self.unavailable.get(provider)

    def snapshot(self) -> dict[ArtifactProvider, str]:
        with self.lock:
            return dict(self.unavailable)


def _unavailable_reason(error: Exception) -> str | None:
    if not isinstance(error, ArtifactProviderError):
        return None
    description = {401: "authentication failed", 403: "authorization failed", 429: "rate limited"}.get(error.status_code)
    return f"{description} (HTTP {error.status_code})" if description else None


@dataclass
class _RunState:
    claimed: dict[str, int] = field(default_factory=dict)
    claim_lock: threading.Lock = field(default_factory=threading.Lock)
    provider_failures: _ProviderFailures = field(default_factory=_ProviderFailures)


@dataclass
class _Resolution:
    request: ArtifactRequest
    matches: list[ArtifactMatch] = field(default_factory=list)
    error: str | None = None
    method: str = "search"
    provider: ArtifactProvider | None = None


class BulkArtifactDownloader:
    """Resolves and downloads each artifact in a worker, one request per worker.

    Each worker resolves its request and downloads the first match immediately, so resolution and download of
    different artifacts overlap. A request with its own `provider` is resolved and downloaded by that provider; the
    others by the provider of the finder, whose providers are tried in the configured order; the winning provider
    downloads its own URL. If two requests resolve to the same target, the first worker to claim it downloads and the
    other is skipped. With failfast, the first failed or not-found result stops new submissions; in-flight workers
    finish, including their downloads, and the remaining requests are marked skipped.
    """

    def __init__(self, finder, download_dir: str | Path, repositories: str | list[str] = None,
                 failfast: bool = False, max_workers: int = 8, first_match: bool = False):
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self._finder = finder
        self._provider = finder.provider
        self._provider.configure_connection_pool(max_workers)
        self._download_dir = Path(download_dir)
        self._default_repositories = self._validate_repositories(repositories, "Bulk 'repositories'")
        self._failfast = failfast
        self._first_match = first_match
        self._max_workers = max_workers

    async def run(self, artifacts: list[ArtifactRequest]) -> BulkDownloadReport:
        started = time.monotonic()
        requests = self._normalize_requests(artifacts)
        if not requests:
            return self._finish(self._report([], started))

        for provider in {id(request.provider): request.provider for request in requests
                         if request.provider is not None and request.provider is not self._provider}.values():
            provider.configure_connection_pool(self._max_workers)
        state = _RunState()
        pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="artifact-bulk")
        try:
            results = await self._run_workers(
                pool, [(state, index, request) for index, request in enumerate(requests)],
                self._process, self._result_failed,
                lambda item, error: BulkDownloadResult(request=item[2], status=BulkDownloadStatus.FAILED, error=self._error_text(error))
            )
            self._mark_skipped(requests, results)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        return self._finish(self._report(results, started))

    async def _run_workers(self, pool: ThreadPoolExecutor, items: list[tuple], worker, is_failure, on_error):
        """Run `worker` over `items` with a sliding window of at most `max_workers` calls.

        Returns one result per item (None for items never submitted after a failfast stop). An exception escaping a
        worker is converted through `on_error`.
        """
        loop = asyncio.get_running_loop()
        results = [None] * len(items)
        pending = {}
        next_index = 0
        aborted = False
        while next_index < len(items) or pending:
            while not aborted and next_index < len(items) and len(pending) < self._max_workers:
                future = loop.run_in_executor(pool, worker, *items[next_index])
                pending[future] = next_index
                next_index += 1
            if not pending:
                break
            done, _ = await asyncio.wait(set(pending), return_when=asyncio.FIRST_COMPLETED)
            for future in done:
                index = pending.pop(future)
                try:
                    results[index] = future.result()
                except Exception as e:
                    results[index] = on_error(items[index], e)
                if self._failfast and is_failure(results[index]):
                    aborted = True
        return results

    def _process(self, state: _RunState, index: int, request: ArtifactRequest) -> BulkDownloadResult:
        search_started = time.monotonic()
        resolution = self._resolve(state, request)
        search_duration = time.monotonic() - search_started
        provider = resolution.provider
        provider_name = provider.get_provider_name() if provider is not None else None

        if resolution.error is not None:
            return self._with_timing(BulkDownloadResult(request=request, status=BulkDownloadStatus.FAILED, error=resolution.error), search_duration, resolution.method)
        if not resolution.matches:
            return self._with_timing(BulkDownloadResult(request=request, status=BulkDownloadStatus.NOT_FOUND, error=NOT_FOUND_ERROR), search_duration, resolution.method)

        match = resolution.matches[0]
        url = match.url
        match_count = len(resolution.matches)
        if match_count > 1:
            logging.warning("Artifact %s matched %s artifacts; selected %s", _describe_request(request), match_count, url_for_log(url))

        try:
            target = self._target_path(provider, request, url)
            key = os.path.normcase(os.path.abspath(str(target)))
            with state.claim_lock:
                owner = state.claimed.get(key)
                if owner is not None:
                    return self._with_timing(BulkDownloadResult(
                        request=request, status=BulkDownloadStatus.SKIPPED, match_count=match_count,
                        resolved_url=url, error=f"Target path '{target}' is already used by request #{owner + 1}",
                        provider_name=provider_name), search_duration, resolution.method, match)
                state.claimed[key] = index
        except Exception as e:
            return self._with_timing(BulkDownloadResult(
                request=request, status=BulkDownloadStatus.FAILED, match_count=match_count,
                resolved_url=url, error=self._error_text(e), provider_name=provider_name),
                search_duration, resolution.method, match)

        download_started = time.monotonic()
        result = self._download(state, provider, request, match, target, match_count)
        result.download_duration = time.monotonic() - download_started
        return self._with_timing(result, search_duration, resolution.method, match)

    @staticmethod
    def _with_timing(result: BulkDownloadResult, search_duration: float, method: str,
                     match: ArtifactMatch | None = None) -> BulkDownloadResult:
        if match is not None:
            result.repository = match.repository
            result.resolved_version = match.resolved_version
        result.search_duration = search_duration
        result.resolution_method = method
        result.total_duration = search_duration + (result.download_duration or 0.0)
        return result

    def _resolve(self, state: _RunState, request: ArtifactRequest) -> _Resolution:
        if request.url is not None:
            return _Resolution(request=request, matches=[ArtifactMatch(url=request.url)], method="url",
                               provider=request.provider or self._provider)
        request_provider = request.provider or self._provider
        provider_group = isinstance(request_provider, MultiArtifactProvider)
        try:
            repositories = request.repositories if request.repositories is not None else self._default_repositories
            search_kwargs = {
                "artifact": request.artifact,
                "latest": True,
                "comparer": self._finder.comparer,
            }
            if self._first_match:
                search_kwargs["first_match"] = True
            if repositories is not None:
                search_kwargs["repositories"] = repositories
            if provider_group:
                search_kwargs["unavailable_providers"] = state.provider_failures.snapshot()
                search_kwargs["on_provider_error"] = state.provider_failures.record
            else:
                reason = state.provider_failures.reason(request_provider)
                if reason is not None:
                    return _Resolution(request=request, error=self._unavailable_error(request_provider, reason))
            search_result = request_provider.search_artifacts(**search_kwargs)
            provider = search_result.provider or request_provider
            return _Resolution(request=request, matches=search_result.matches,
                               method=search_result.method, provider=provider)
        except Exception as e:
            if not provider_group:
                state.provider_failures.record(request_provider, e)
            return _Resolution(request=request, error=self._error_text(e))

    @staticmethod
    def _unavailable_error(provider: ArtifactProvider, reason: str) -> str:
        return f"Provider '{provider.get_provider_name()}' unavailable: {reason}"

    def _download(self, state: _RunState, provider: ArtifactProvider, request: ArtifactRequest,
                  match: ArtifactMatch, target: Path, match_count: int) -> BulkDownloadResult:
        url = match.url
        part_path = None
        provider_name = provider.get_provider_name()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            part_path = target.parent / f".download-{uuid.uuid4().hex}.part"
            provider.download_artifact(resource_url=url, local_path=part_path)
            os.replace(part_path, target)
        except Exception as e:
            state.provider_failures.record(provider, e)
            if part_path is not None:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return BulkDownloadResult(request=request, status=BulkDownloadStatus.FAILED, match_count=match_count,
                                      resolved_url=url, error=self._error_text(e), provider_name=provider_name)
        return BulkDownloadResult(request=request, status=BulkDownloadStatus.DOWNLOADED, match_count=match_count,
                                  resolved_url=url, local_path=target, provider_name=provider_name)

    def _target_path(self, provider: ArtifactProvider, request: ArtifactRequest, url: str) -> Path:
        if request.target_path is not None:
            path = Path(request.target_path)
            target = path if path.is_absolute() else self._download_dir / path
        else:
            filename = provider.get_resource_filename(url)
            if not filename:
                raise ValueError(f"Could not derive a file name from '{url_for_log(url)}'")
            target = self._download_dir / filename
        if not target.name:
            raise ValueError(f"Invalid target path '{target}'")
        return target

    def _normalize_requests(self, artifacts: list[ArtifactRequest]) -> list[ArtifactRequest]:
        requests = []
        for request in artifacts:
            if not isinstance(request, ArtifactRequest):
                raise TypeError("Bulk artifacts must be ArtifactRequest instances")
            if request.url is not None:
                self._validate_url(request)
                if request.artifact is not None or request.repositories is not None:
                    raise Exception("A request with a 'url' is downloaded as it stands: no artifact, no repositories")
                requests.append(request)
                continue
            if not request.artifact or not request.artifact.artifact_id or not request.artifact.version:
                raise Exception("Artifact 'artifact_id' and 'version' must be specified!")
            label = f"Artifact '{request.artifact.artifact_id}' repositories"
            if isinstance(request.repositories, dict):
                normalized = {}
                for provider_label, keys in request.repositories.items():
                    if not isinstance(provider_label, str) or not provider_label.strip():
                        raise Exception(f"{label} must use non-empty provider labels as keys")
                    normalized[provider_label] = self._validate_repositories(keys, f"{label} of '{provider_label}'")
                request = replace(request, repositories=normalized)
            else:
                self._validate_repositories(request.repositories, label)
            requests.append(request)
        return requests

    @staticmethod
    def _validate_url(request: ArtifactRequest) -> None:
        if not isinstance(request.url, str) or not request.url.strip():
            raise Exception("Artifact 'url' must be a non-empty URL")

    @staticmethod
    def _validate_repositories(repositories: str | list[str] | None, label: str) -> list[str] | None:
        if repositories is None:
            return None
        keys = normalize_repository_keys(repositories)
        if not keys:
            raise Exception(f"{label} must contain at least one repository key")
        return keys

    @staticmethod
    def _result_failed(result: BulkDownloadResult) -> bool:
        return not result.succeeded

    def _mark_skipped(self, requests: list[ArtifactRequest], results: list):
        for index, result in enumerate(results):
            if result is None:
                results[index] = self._skipped_result(requests[index])

    @staticmethod
    def _skipped_result(request: ArtifactRequest) -> BulkDownloadResult:
        return BulkDownloadResult(request=request, status=BulkDownloadStatus.SKIPPED, error=SKIPPED_ERROR)

    @staticmethod
    def _error_text(error: Exception) -> str:
        return str(error) or type(error).__name__

    @staticmethod
    def _report(results: list, started: float) -> BulkDownloadReport:
        return BulkDownloadReport(results=results, elapsed_seconds=time.monotonic() - started)

    def _finish(self, report: BulkDownloadReport) -> BulkDownloadReport:
        self._log_report(report)
        if self._failfast and report.status == BulkDownloadReportStatus.FAILED:
            raise BulkArtifactDownloadError(f"Bulk artifact download stopped: {report.downloaded_count} of {report.requested_count} artifacts downloaded", report)
        return report

    @staticmethod
    def _log_report(report: BulkDownloadReport):
        lines = ["\n## Bulk Download Report ##"]

        def error_line(result: BulkDownloadResult) -> str:
            return f"  {_describe_request(result.request)} -> {result.error}{_format_timing(result)}"

        sections = (
            ("downloaded", BulkDownloadStatus.DOWNLOADED, lambda result: f"  {_describe_request(result.request)} -> {result.local_path}{_format_timing(result)}"),
            ("not found", BulkDownloadStatus.NOT_FOUND, lambda result: f"  {_describe_request(result.request)}{_format_timing(result)}"),
            ("failed", BulkDownloadStatus.FAILED, error_line),
            ("skipped", BulkDownloadStatus.SKIPPED, error_line),
        )
        for title, status, format_line in sections:
            group = [result for result in report.results if result.status == status]
            if group:
                lines.append(f"{title}:")
                lines.extend(format_line(result) for result in group)
        lines.append(
            f"\n{report.requested_count} requested, {report.resolved_count} resolved, "
            f"{report.downloaded_count} downloaded, {report.not_found_count} not found, "
            f"{report.failed_count} failed, {report.skipped_count} skipped in {report.elapsed_seconds:.2f}s")
        logging.info("\n".join(lines))


def _describe_artifact(artifact: Artifact) -> str:
    group = f"{artifact.group_id}:" if artifact.group_id else ""
    return f"{group}{artifact.artifact_id}:{artifact.version} ({artifact.extension})"


def _describe_request(request: ArtifactRequest) -> str:
    return f"url {url_for_log(request.url)}" if request.url is not None else _describe_artifact(request.artifact)


def _format_timing(result: BulkDownloadResult) -> str:
    parts = []
    if result.provider_name:
        parts.append(result.provider_name)
    if result.repository:
        parts.append(result.repository)
    if result.resolution_method:
        parts.append(result.resolution_method)
    if result.search_duration is not None:
        parts.append(f"{result.search_duration:.3f}s")
    if result.download_duration is not None:
        parts.append(f"{result.download_duration:.3f}s")
    return f" [{' | '.join(parts)}]" if parts else ""
