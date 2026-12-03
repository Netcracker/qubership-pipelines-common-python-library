import logging

from qubership_pipelines_common_library.v2.appregdef_client.model.bulk import (
    BulkDownloadReport,
    BulkDownloadResult,
    BulkDownloadStatus,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import ArtifactDownloadError

logger = logging.getLogger(__name__)


def error_result(appver: str, error: Exception, duration: float = None) -> BulkDownloadResult:
    """Turn an exception into a failed or not-found bulk result."""
    if isinstance(error, ArtifactDownloadError):
        status = BulkDownloadStatus.NOT_FOUND if error.is_not_found else BulkDownloadStatus.FAILED
        return BulkDownloadResult(appver, status, error=str(error), attempts=list(error.attempts), duration=duration)
    return BulkDownloadResult(appver, BulkDownloadStatus.FAILED, error=str(error) or type(error).__name__, duration=duration)


def skipped_result(appver: str) -> BulkDownloadResult:
    """Return the result for an item skipped after an earlier failure."""
    return BulkDownloadResult(appver, BulkDownloadStatus.SKIPPED, error="Skipped because an earlier artifact failed")


def log_report(report: BulkDownloadReport) -> None:
    """Log a bulk report with one section per status."""
    lines = ["\n## Bulk Download Report ##"]
    sections = (
        ("downloaded", BulkDownloadStatus.DOWNLOADED,
         lambda result: f"  {result.appver} -> {result.local_path}{_format_duration(result)}"),
        ("not found", BulkDownloadStatus.NOT_FOUND,
         lambda result: f"  {result.appver}{_format_duration(result)}"),
        ("failed", BulkDownloadStatus.FAILED, _format_failure),
        ("skipped", BulkDownloadStatus.SKIPPED,
         lambda result: f"  {result.appver}{_format_duration(result)}"),
    )
    for title, status, format_line in sections:
        group = [result for result in report.results if result.status == status]
        if group:
            lines.append(f"{title}:")
            lines.extend(format_line(result) for result in group)
    lines.append(
        f"\n{report.requested_count} requested, {report.downloaded_count} downloaded, "
        f"{report.not_found_count} not found, {report.failed_count} failed, "
        f"{report.skipped_count} skipped in {report.elapsed_seconds:.2f}s")
    logger.info("\n".join(lines))


def _format_failure(result: BulkDownloadResult) -> str:
    error_lines = (result.error or "unknown error").splitlines()
    lines = [f"  {result.appver} -> {error_lines[0]}{_format_duration(result)}"]
    lines.extend(f"    {line.lstrip()}" for line in error_lines[1:])
    return "\n".join(lines)


def _format_duration(result: BulkDownloadResult) -> str:
    return f" [{result.duration:.3f}s]" if result.duration is not None else ""
