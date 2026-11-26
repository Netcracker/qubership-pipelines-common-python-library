import logging

from pathlib import Path

from qubership_pipelines_common_library.v2.appregdef_client.model.bulk import BulkDownloadReport
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    AppRegDefError,
    DefinitionAlreadyExistsError,
    DefinitionNotFoundError,
    ValidationError,
    ValidationIssue,
    ValidationReport,
)
from qubership_pipelines_common_library.v2.appregdef_client.utils.git_workspace import GitWorkspace
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import (
    KIND_APP_DEF,
    KIND_REG_DEF,
    validate_def_name,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import (
    Application,
    ApplicationDefinition,
    RegistryDefinition,
    split_appver,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.strategy import RepositoryOrderStrategy
from qubership_pipelines_common_library.v2.appregdef_client.utils.constants import DEFAULT_MAX_CONCURRENCY
from qubership_pipelines_common_library.v2.appregdef_client.utils.downloader import ArtifactDownloader
from qubership_pipelines_common_library.v2.appregdef_client.utils.provider import build_provider
from qubership_pipelines_common_library.v2.appregdef_client.utils.repository import LocalDefinitionsRepository
from qubership_pipelines_common_library.v2.appregdef_client.utils.validator import (
    DefinitionsValidator,
    name_mismatch_issue,
)

logger = logging.getLogger(__name__)


class AppRegDefClient:
    """Read, validate, and write the definitions of a defs repository.
    Download DD or SD artifacts by 'app:ver' (incl. in bulk).

    Preview API: the contract may change, including in breaking ways, between minor releases!
    """

    def __init__(self, repository: LocalDefinitionsRepository,
                 validator: DefinitionsValidator = None,
                 git_workspace: GitWorkspace = None,
                 downloader: ArtifactDownloader = None):
        self._repository = repository
        self._validator = validator or DefinitionsValidator()
        self._git = git_workspace
        self._downloader = downloader or ArtifactDownloader()

    @classmethod
    def open_local(cls, local_dir: str | Path | None = None,
                   appdefs_dir: str | Path | None = None, regdefs_dir: str | Path | None = None) -> "AppRegDefClient":
        """Open a local definitions layout without Git operations.

        Pass either ``local_dir`` to a root containing ``AppDefs/`` and ``RegDefs/``, or both ``appdefs_dir`` and
        ``regdefs_dir`` to use explicit directories.
        """
        return cls(LocalDefinitionsRepository(local_dir, appdefs_dir=appdefs_dir, regdefs_dir=regdefs_dir))

    @classmethod
    def open_remote(cls, git_url: str, ref: str = "main", workdir: str | Path = None,
                    git_auth: dict = None, author: tuple[str, str] = None) -> "AppRegDefClient":
        """Clone a definitions repository and return a client over the fresh checkout."""
        workspace = GitWorkspace.clone(git_url, branch=ref, workdir=workdir, git_auth=git_auth, author=author)
        try:
            return cls(LocalDefinitionsRepository(workspace.path), git_workspace=workspace)
        except Exception:
            workspace.close()
            raise

    @property
    def path(self) -> Path | None:
        return self._repository.root

    def validate_all(self) -> ValidationReport:
        """Validate every definition and the references between them."""
        logger.info("Validating AppRegDef storage repository '%s'", self._repository.location)
        report = self._validator.validate_repository(self._repository)
        logger.info(f"Validation finished: {report.definition_counts.get(KIND_APP_DEF, 0)} appdef(s), {report.definition_counts.get(KIND_REG_DEF, 0)} regdef(s), {len(report.issues)} issue(s)")
        return report

    def resolve(self, name: str, registry_cache: dict[str, RegistryDefinition] = None) -> Application:
        """Join an ApplicationDefinition with the RegistryDefinition it references.

        ``registry_cache``, when supplied, is filled with the resolved RegistryDefinition keyed by name.
        """
        application_definition = self.get_appdef(name)
        registry_name = application_definition.registry_name
        cache = registry_cache if registry_cache is not None else {}
        registry = cache.get(registry_name)
        if registry is None:
            registry = self.get_regdef(registry_name)
            cache[registry_name] = registry
        return Application.join(application_definition, registry)

    def download_artifact(self, appver: str, target: str | Path,
                          access_role: str = "read", strategy: RepositoryOrderStrategy = None) -> Path:
        """Download the DD or SD artifact for an ``app:version`` reference.

        A directory target receives ``<target>/<app>/<version>/<dd.json|sd.yaml>``; file target is used as the file path.
        ``access_role`` selects the ``accessRoles`` entry that supplies the credentials for a v2 registry.
        ``strategy`` defaults to ``RepositoryOrderStrategy.default()``; a custom strategy probes only the listed
        repositories, in the given order, and a parallel strategy returns the first successful download.
        The call blocks and cannot run inside an active event loop.
        """
        app_name, version = split_appver(appver)
        application = self.resolve(app_name)
        logger.info("Downloading artifact '%s'...", appver)
        path = self._downloader.download(application, version, target, access_role=access_role, strategy=strategy or RepositoryOrderStrategy.default())
        logger.info("Downloaded artifact '%s' from registry '%s' to '%s'", appver, application.registry_definition.name, path)
        return path

    def download_artifacts(self, appvers: list[str], target: str | Path,
                           access_role: str = "read", strategy: RepositoryOrderStrategy = None,
                           max_concurrency: int = DEFAULT_MAX_CONCURRENCY, failfast: bool = True) -> BulkDownloadReport:
        """Download DD or SD artifacts for multiple ``app:version`` references.

        Duplicate references are downloaded once. ``target`` is a directory root; each artifact is written to
        ``<target>/<app>/<version>/dd.json`` or ``sd.yaml``. If any item does not download, ``BulkDownloadError``
        carries the report. With ``failfast`` (the default), the first failure stops new work, in-flight downloads
        finish, and the rest are skipped; pass ``failfast=False`` to attempt every item before reporting. The call
        blocks and cannot run inside an active event loop.
        """
        registry_cache: dict[str, RegistryDefinition] = {}
        return self._downloader.bulk_download(
            appvers, target, resolve_app=lambda name: self.resolve(name, registry_cache),
            access_role=access_role, strategy=strategy or RepositoryOrderStrategy.default(),
            max_concurrency=max_concurrency, failfast=failfast)

    def create_provider(self, registry_name: str, artifact_type: str = "mavenDD", access_role: str = "read"):
        """Build an artifacts_finder provider from a v2 registry definition."""
        registry_definition = self.get_regdef(registry_name)
        return build_provider(registry_definition, artifact_type, access_role, self._downloader.auth_resolver)

#region AppDef/RegDef CRUD
    def get_appdef(self, name: str) -> ApplicationDefinition:
        """Return one ApplicationDefinition by name."""
        return _parse_model(ApplicationDefinition.from_dict, self._read_checked(KIND_APP_DEF, name))

    def get_regdef(self, name: str) -> RegistryDefinition:
        """Return one RegistryDefinition by name."""
        return _parse_model(RegistryDefinition.from_dict, self._read_checked(KIND_REG_DEF, name))

    def create_appdef(self, data: dict | ApplicationDefinition) -> ApplicationDefinition:
        """Validate and add a new ApplicationDefinition."""
        return self._create(KIND_APP_DEF, data, ApplicationDefinition.from_dict)

    def create_regdef(self, data: dict | RegistryDefinition) -> RegistryDefinition:
        """Validate and add a new RegistryDefinition."""
        return self._create(KIND_REG_DEF, data, RegistryDefinition.from_dict)

    def update_appdef(self, data: dict | ApplicationDefinition) -> ApplicationDefinition:
        """Validate and replace an existing ApplicationDefinition."""
        return self._update(KIND_APP_DEF, data, ApplicationDefinition.from_dict)

    def update_regdef(self, data: dict | RegistryDefinition) -> RegistryDefinition:
        """Validate and replace an existing RegistryDefinition."""
        return self._update(KIND_REG_DEF, data, RegistryDefinition.from_dict)

    def delete_appdef(self, name: str) -> None:
        """Delete an ApplicationDefinition."""
        self._delete(KIND_APP_DEF, name)

    def delete_regdef(self, name: str) -> None:
        """Delete a RegistryDefinition."""
        self._delete(KIND_REG_DEF, name)
#endregion

    def close(self) -> None:
        """Release the clone directory."""
        if self._git:
            self._git.close()

    def __enter__(self) -> "AppRegDefClient":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _read_checked(self, kind: str, name: str) -> dict:
        data = self._repository.read(kind, name)
        report = self._validator.validate(kind, data)
        if data.get("name") != name:
            report.add(name_mismatch_issue(name, data))
        report.raise_on_errors()
        return data

    def _create(self, kind: str, data: dict, parse_model):
        return self._store(kind, data, must_exist=False, parse_model=parse_model)

    def _update(self, kind: str, data: dict, parse_model):
        return self._store(kind, data, must_exist=True, parse_model=parse_model)

    def _store(self, kind: str, data: dict, must_exist: bool, parse_model):
        data = _as_mapping(data)
        self._check_def(kind, data)
        name = _def_name(data)
        validate_def_name(name)
        exists = self._repository.exists(kind, name)
        if exists and not must_exist:
            raise DefinitionAlreadyExistsError(kind, name)
        if must_exist and not exists:
            raise DefinitionNotFoundError(kind, name)
        definition = _parse_model(parse_model, data)
        verb, action = ("Update", "Updating") if must_exist else ("Add", "Creating")
        logger.info("%s %s '%s'", action, kind, name)
        path = self._repository.write(kind, name, data)
        self._commit(path, f"{verb} {kind} '{name}'")
        return definition

    def _delete(self, kind: str, name: str) -> None:
        logger.info("Deleting %s '%s'", kind, name)
        path = self._repository.delete(kind, name)
        self._commit(path, f"Delete {kind} '{name}'")

    def _check_def(self, kind: str, data: dict) -> None:
        self._validator.validate(kind, data).raise_on_errors()

    def _commit(self, path: Path, message: str) -> None:
        if self._git:
            self._git.commit_and_push([path], message)


def _as_mapping(data) -> dict:
    to_dict = getattr(data, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    return data


def _def_name(data: dict) -> str:
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name:
        raise AppRegDefError("The definition has no 'name'")
    return name


def _parse_model(factory, data: dict):
    try:
        return factory(data)
    except ValueError as error:
        raise ValidationError([ValidationIssue("$", "invalid-definition", str(error))]) from None
