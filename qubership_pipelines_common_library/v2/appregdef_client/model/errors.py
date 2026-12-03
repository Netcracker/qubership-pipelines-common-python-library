from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationIssue:
    """One problem found in a definition, with the object path it belongs to."""

    path: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message


class ValidationReport:
    """Collected validation issues, so a caller can report all problems in one pass."""

    def __init__(self, issues: list[ValidationIssue] = None):
        self.issues = list(issues or [])
        self.definition_counts: dict[str, int] = {}

    @property
    def is_valid(self) -> bool:
        return not self.issues

    def __bool__(self) -> bool:
        return self.is_valid

    def add(self, issue: ValidationIssue) -> None:
        self.issues.append(issue)

    def extend(self, issues: list[ValidationIssue]) -> None:
        self.issues.extend(issues)

    def raise_on_errors(self) -> None:
        if self.issues:
            raise ValidationError(self.issues)


class AppRegDefError(Exception):
    """Base class for appregdef-client errors."""


class DefinitionNotFoundError(AppRegDefError):
    """Raised when a named definition is absent from the repository."""

    def __init__(self, kind: str, name: str):
        self.kind = kind
        self.name = name
        super().__init__(f"{kind} '{name}' was not found")


class DefinitionAlreadyExistsError(AppRegDefError):
    """Raised when create targets a name that already exists."""

    def __init__(self, kind: str, name: str):
        self.kind = kind
        self.name = name
        super().__init__(f"{kind} '{name}' already exists")


class DefinitionParseError(AppRegDefError):
    """Raised when a definition or schema file cannot be read as YAML or JSON."""

    def __init__(self, path: str, message: str):
        self.path = path
        super().__init__(f"Cannot parse '{path}': {message}")


class SchemaNotFoundError(AppRegDefError):
    """Raised when the repository has no schema for an object kind and version."""

    def __init__(self, kind: str, version: str = None, path: str = None):
        self.kind = kind
        self.version = version
        self.path = path
        if path:
            message = f"Schema '{path}' for {kind} was not found"
        else:
            message = f"Cannot resolve a schema for {kind} version '{version}'"
        super().__init__(message)


class ValidationError(AppRegDefError):
    """Raised when definitions fail schema or semantic validation.

    The message starts with the issue count and lists every issue on its own line.
    """

    def __init__(self, issues: list[ValidationIssue]):
        self.issues = list(issues)
        count = len(self.issues)
        header = f"{count} issue(s)"
        lines = [header, *(f"  - [{issue.code}] {issue}" for issue in self.issues)]
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class DownloadAttempt:
    """One candidate URL tried during an artifact download."""

    url: str
    status: int | None = None
    error: str | None = None

    def __str__(self) -> str:
        if self.error:
            return f"{self.url} -> {self.error}"
        return f"{self.url} -> HTTP {self.status}"


class ArtifactDownloadError(AppRegDefError):
    """Raised when no candidate repository served the requested artifact.

    ``attempts`` keeps every URL tried, with its status or request error.
    """

    def __init__(self, appver: str, attempts: list[DownloadAttempt], reason: str = None):
        self.appver = appver
        self.attempts = list(attempts)
        header = f"Artifact '{appver}' was not downloaded"
        if reason:
            header = f"{header} ({reason})"
        lines = [f"{header}; {len(self.attempts)} attempt(s):"]
        lines.extend(f"  - {attempt}" for attempt in self.attempts)
        super().__init__("\n".join(lines))

    @property
    def is_not_found(self) -> bool:
        """Return whether every attempt reported HTTP 404."""
        return bool(self.attempts) and all(attempt.status == 404 for attempt in self.attempts)


class GitOperationError(AppRegDefError):
    """Raised when a Git clone, commit, or push fails."""
