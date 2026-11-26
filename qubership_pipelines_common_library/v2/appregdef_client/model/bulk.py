from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    AppRegDefError,
    DownloadAttempt,
)


class BulkDownloadStatus(StrEnum):
    DOWNLOADED = "downloaded"
    NOT_FOUND = "not_found"
    FAILED = "failed"
    SKIPPED = "skipped"


class BulkDownloadReportStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"


@dataclass
class BulkDownloadResult:
    """Outcome of one ``app:version`` in a bulk download."""

    appver: str
    status: BulkDownloadStatus
    local_path: Path | None = None
    error: str | None = None
    attempts: list[DownloadAttempt] = field(default_factory=list)
    duration: float | None = None


@dataclass
class BulkDownloadReport:
    """Per-item results of a bulk download, with counts and a JSON-serializable form."""

    results: list[BulkDownloadResult]
    elapsed_seconds: float = 0.0

    @property
    def status(self) -> BulkDownloadReportStatus:
        if all(result.status == BulkDownloadStatus.DOWNLOADED for result in self.results):
            return BulkDownloadReportStatus.SUCCESS
        return BulkDownloadReportStatus.FAILED

    @property
    def requested_count(self) -> int:
        return len(self.results)

    @property
    def downloaded_count(self) -> int:
        return self._count(BulkDownloadStatus.DOWNLOADED)

    @property
    def not_found_count(self) -> int:
        return self._count(BulkDownloadStatus.NOT_FOUND)

    @property
    def failed_count(self) -> int:
        return self._count(BulkDownloadStatus.FAILED)

    @property
    def skipped_count(self) -> int:
        return self._count(BulkDownloadStatus.SKIPPED)

    def _count(self, status: BulkDownloadStatus) -> int:
        return sum(1 for result in self.results if result.status == status)

    def to_dict(self) -> dict:
        """Return a JSON-serializable representation of this report."""
        return {
            "status": self.status.value,
            "elapsed_seconds": self.elapsed_seconds,
            "counts": {
                "requested": self.requested_count,
                "downloaded": self.downloaded_count,
                "not_found": self.not_found_count,
                "failed": self.failed_count,
                "skipped": self.skipped_count,
            },
            "results": [
                {
                    "appver": result.appver,
                    "status": result.status.value,
                    "local_path": str(result.local_path) if result.local_path else None,
                    "error": result.error,
                    "duration": result.duration,
                    "attempts": [{"url": attempt.url, "status": attempt.status, "error": attempt.error} for attempt in result.attempts],
                }
                for result in self.results
            ],
        }


class BulkDownloadError(AppRegDefError):
    def __init__(self, report: BulkDownloadReport):
        self.report = report
        super().__init__(f"Bulk artifact download failed: {report.downloaded_count} of {report.requested_count} artifacts downloaded")
