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

    A request names its artifact either by coordinates (`artifact`, resolved by the provider's search) or by a `url`
    already known to the caller; a request with a `url` is downloaded as it stands, with no search at all. Exactly
    one of the two is set.

    `provider` routes the request to its own registry; without it the request uses the provider of the finder. One
    bulk run can so serve artifacts of several registries, each through the provider, and the connection pool, of
    its registry.

    `repositories` takes ordered repository keys, or a dict of provider label to repository keys: a dict is a scope
    for a `MultiArtifactProvider` built from a dict, and the request is then resolved only by the named providers,
    each with its own keys. A `url` request takes no repositories.
    """
    artifact: Artifact | None = None
    repositories: str | list[str] | dict[str, str | list[str]] | None = None
    target_path: str | Path | None = None
    provider: ArtifactProvider | None = None
    url: str | None = None
