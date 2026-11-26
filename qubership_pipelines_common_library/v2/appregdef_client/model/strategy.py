from dataclasses import dataclass
from typing import Sequence

from qubership_pipelines_common_library.v2.appregdef_client.model.defs import normalize_repository_key
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError

DEFAULT_MODE = "default"
CUSTOM_MODE = "custom"
PARALLEL_MODE = "parallel"


@dataclass(frozen=True)
class RepositoryCandidate:
    key: str
    url: str


@dataclass(frozen=True)
class RepositoryOrderStrategy:
    """Selects which repositories a download probes and in what order."""

    mode: str
    keys: tuple[str, ...] = ()

    def __post_init__(self):
        if self.mode not in (DEFAULT_MODE, CUSTOM_MODE, PARALLEL_MODE):
            raise AppRegDefError(f"Unknown repository order strategy mode '{self.mode}'")
        if self.mode == CUSTOM_MODE and not self.keys:
            raise AppRegDefError("A custom repository order must name at least one repository")
        if self.mode != CUSTOM_MODE and self.keys:
            raise AppRegDefError("Only a custom repository order may name repositories")

    @property
    def is_custom(self) -> bool:
        return self.mode == CUSTOM_MODE

    @property
    def is_parallel(self) -> bool:
        return self.mode == PARALLEL_MODE

    @classmethod
    def default(cls) -> "RepositoryOrderStrategy":
        """Probe every repository in declaration order."""
        return cls(DEFAULT_MODE)

    @classmethod
    def custom(cls, keys: str | Sequence[str]) -> "RepositoryOrderStrategy":
        """Probe only the listed repositories, in the given order."""
        if isinstance(keys, str):
            keys = [keys]
        normalized = []
        for key in keys:
            if not isinstance(key, str) or not key.strip():
                raise AppRegDefError(f"Repository order key {key!r} must be a non-empty string")
            normalized.append(normalize_repository_key(key.strip()))
        return cls(CUSTOM_MODE, tuple(dict.fromkeys(normalized)))

    @classmethod
    def parallel(cls) -> "RepositoryOrderStrategy":
        """Race every repository and return the first successful download."""
        return cls(PARALLEL_MODE)

    # todo: New strategies - Snapshot-to-Release, Release-to-Snapshot, etc.

def select_repositories(candidates: Sequence[RepositoryCandidate], strategy: RepositoryOrderStrategy) -> list[RepositoryCandidate]:
    """Return the repositories a download probes, in probe order."""
    if not strategy.is_custom:
        return list(candidates)

    selected = []
    unmatched = []
    for key in strategy.keys:
        matches = [candidate for candidate in candidates if candidate.key == key]
        if not matches:
            unmatched.append(key)
            continue
        selected.extend(matches)
    if unmatched:
        known = ", ".join(dict.fromkeys(candidate.key for candidate in candidates)) or "none"
        raise AppRegDefError(f"Repository order names unknown repositories: {', '.join(unmatched)}; known repositories: {known}")
    return selected
