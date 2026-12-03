from dataclasses import dataclass
from pathlib import Path

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.strategy import (
    RepositoryCandidate,
    RepositoryOrderStrategy,
)


@dataclass(frozen=True)
class MavenArtifactRequest:
    """One Maven artifact request shared by every repository probe."""

    appver: str
    version: str
    group_path: str
    artifact_id: str


@dataclass
class _PreparedDownload:
    appver: str
    request: MavenArtifactRequest
    target_path: Path
    candidates: list[RepositoryCandidate]
    auth: httpx.BasicAuth | None
    strategy: RepositoryOrderStrategy
