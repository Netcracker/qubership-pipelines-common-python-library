from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact import Artifact

if TYPE_CHECKING:
    from qubership_pipelines_common_library.v2.artifacts_finder.model.artifact_provider import ArtifactProvider


@dataclass
class ArtifactRequest:
    """One artifact of a bulk download.

    `provider` routes the request to its own registry; without it the request uses the provider of the finder. One
    bulk run can so serve artifacts of several registries, each through the provider, and the connection pool, of
    its registry.
    """
    artifact: Artifact
    repositories: str | list[str] | None = None
    target_path: str | Path | None = None
    provider: ArtifactProvider | None = None
