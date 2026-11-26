import json

from importlib.resources import files

from jsonschema import validators
from jsonschema.exceptions import SchemaError

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    DefinitionParseError,
    SchemaNotFoundError,
    ValidationIssue,
    ValidationReport,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import (
    KIND_APP_DEF,
    KIND_REG_DEF,
    schema_folder,
    schema_major,
)

SCHEMA_PACKAGE = "qubership_pipelines_common_library.v2.appregdef_client.schemas"

AUTH_METHODS_BY_PROVIDER = {
    "artifactory": {"anonymous", "userPass"},
    "nexus": {"anonymous", "userPass"},
    "gcp": {"anonymous", "serviceAccount", "federation"},
    "aws": {"anonymous", "secret", "assumeRole"},
    "azure": {"anonymous", "oauth2"},
}

ACCESS_ROLES = {"read", "publish", "manage"}


def name_mismatch_issue(name: str, data: dict, path: str = "name") -> ValidationIssue:
    """Build the issue for a definition whose name differs from its file name."""
    return ValidationIssue(path, "name-mismatch", f"the def name '{data.get('name')}' does not match the file name '{name}'")


def _load_schema(kind: str, major: int) -> dict:
    resource = files(SCHEMA_PACKAGE).joinpath(schema_folder(kind), f"v{major}.schema.json")
    if not resource.is_file():
        raise SchemaNotFoundError(kind, str(major), str(resource))
    try:
        return json.loads(resource.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise DefinitionParseError(str(resource), str(error)) from error


class DefinitionsValidator:
    """Validates definitions against the JSON Schemas bundled with the library.

    Schema validation covers the object shape. Semantic checks cover the provider and repository
    rules that JSON Schema cannot express, such as auth profile references and the provider and
    auth method matrix.
    """

    def __init__(self):
        self._validators = {}

    def validate(self, kind: str, data: dict) -> ValidationReport:
        """Validate one definition and return every issue found."""
        report = ValidationReport()
        if not isinstance(data, dict):
            report.add(ValidationIssue("$", "invalid-definition", "the definition must be a mapping"))
            return report

        declared_kind = data.get("kind")
        if declared_kind is not None and declared_kind != kind:
            report.add(ValidationIssue("kind", "kind-mismatch", f"expected kind '{kind}', found '{declared_kind}'"))

        try:
            validator = self._validator_for(kind, data.get("version"))
        except SchemaNotFoundError as error:
            report.add(ValidationIssue("version", "schema-not-found", str(error)))
            return report
        except DefinitionParseError as error:
            report.add(ValidationIssue("version", "invalid-schema", str(error)))
            return report
        except SchemaError as error:
            report.add(ValidationIssue("version", "invalid-schema", str(error)))
            return report

        for error in sorted(validator.iter_errors(data), key=_error_sort_key):
            report.add(ValidationIssue(_error_path(error), "schema", error.message))

        if kind == KIND_REG_DEF:
            report.extend(self._validate_regdef_semantics(data))
        return report

    def validate_repository(self, repository) -> ValidationReport:
        """Validate every definition in a repository and the references between them.

        The scan is not all-or-nothing: a malformed file becomes one more issue in the report,
        and the remaining files are still validated.
        """
        report = ValidationReport()
        names_by_kind = {}
        appdefs = {}
        for kind in (KIND_APP_DEF, KIND_REG_DEF):
            source = repository.defs_label(kind)
            try:
                names = repository.list(kind)
            except Exception as error:
                report.add(ValidationIssue(source, "read-error", str(error)))
                names = []
            names_by_kind[kind] = set(names)
            report.definition_counts[kind] = len(names)
            for name in names:
                file_source = repository.defs_label(kind, name)
                try:
                    data = repository.read(kind, name)
                except Exception as error:
                    report.add(ValidationIssue(file_source, "read-error", str(error)))
                    continue
                if kind == KIND_APP_DEF:
                    appdefs[name] = data
                if data.get("name") != name:
                    report.add(name_mismatch_issue(name, data, f"{file_source}.name"))
                try:
                    issues = self.validate(kind, data).issues
                except Exception as error:
                    report.add(ValidationIssue(file_source, "validation-error", str(error)))
                    continue
                for issue in issues:
                    report.add(ValidationIssue(f"{file_source}:{issue.path}", issue.code, issue.message))

        for name in sorted(appdefs):
            registry_name = appdefs[name].get("registryName")
            if registry_name and registry_name not in names_by_kind[KIND_REG_DEF]:
                report.add(ValidationIssue(f"{repository.defs_label(KIND_APP_DEF, name)}.registryName", "unknown-registry", f"registry definition '{registry_name}' does not exist"))
        return report

    def _validator_for(self, kind: str, version):
        major = schema_major(version)
        if major is None:
            raise SchemaNotFoundError(kind, str(version))
        key = (kind, major)
        if key not in self._validators:
            schema = _load_schema(kind, major)
            validator_class = validators.validator_for(schema)
            validator_class.check_schema(schema)
            self._validators[key] = validator_class(schema)
        return self._validators[key]

    @staticmethod
    def _validate_regdef_semantics(data: dict) -> list[ValidationIssue]:
        issues = []
        auth_config = data.get("authConfig")
        registries = data.get("registries")

        if auth_config is not None and not isinstance(auth_config, dict):
            issues.append(ValidationIssue("authConfig", "invalid-auth-config", "authConfig must be a mapping"))
            auth_config = {}
        auth_config = auth_config or {}

        for name, config in auth_config.items():
            path = f"authConfig.{name}"
            if not isinstance(config, dict):
                issues.append(ValidationIssue(path, "invalid-auth-config", "the auth profile must be a mapping"))
                continue
            provider = config.get("provider")
            method = config.get("authMethod")
            allowed_methods = AUTH_METHODS_BY_PROVIDER.get(provider)
            if allowed_methods is not None and isinstance(method, str) and method not in allowed_methods:
                issues.append(ValidationIssue(f"{path}.authMethod", "unsupported-auth-method", f"'{method}' is not valid for provider '{provider}'"))
            roles = config.get("accessRoles")
            if roles is None:
                continue
            if not isinstance(roles, dict):
                issues.append(ValidationIssue(f"{path}.accessRoles", "invalid-access-role", "accessRoles must be a mapping"))
                continue
            for role, cred_id in roles.items():
                if role not in ACCESS_ROLES:
                    issues.append(ValidationIssue(f"{path}.accessRoles.{role}", "invalid-access-role", f"unknown role '{role}'"))
                if not isinstance(cred_id, str) or not cred_id:
                    issues.append(ValidationIssue(f"{path}.accessRoles.{role}", "invalid-access-role", "the credId must be a non-empty string"))

        referenced_profiles = set()
        seen_artifact_types = set()
        if isinstance(registries, list):
            for index, entry in enumerate(registries):
                path = f"registries.{index}"
                if not isinstance(entry, dict):
                    issues.append(ValidationIssue(path, "invalid-registry-entry", "the registry entry must be a mapping"))
                    continue
                artifact_type = entry.get("artifactType")
                if isinstance(artifact_type, str):
                    if artifact_type in seen_artifact_types:
                        issues.append(ValidationIssue(f"{path}.artifactType", "duplicate-artifact-type", f"artifact type '{artifact_type}' appears more than once"))
                    seen_artifact_types.add(artifact_type)
                auth_ref = entry.get("authConfig")
                if isinstance(auth_ref, str):
                    referenced_profiles.add(auth_ref)
                    if auth_ref not in auth_config:
                        issues.append(ValidationIssue(f"{path}.authConfig", "unknown-auth-config", f"auth profile '{auth_ref}' is not declared in authConfig"))
                repositories = entry.get("repositories")
                if not isinstance(repositories, list):
                    continue
                seen_types = set()
                for repo_index, repo in enumerate(repositories):
                    if not isinstance(repo, dict):
                        continue
                    repository_type = repo.get("type")
                    if not isinstance(repository_type, str):
                        continue
                    if repository_type in seen_types:
                        issues.append(ValidationIssue(f"{path}.repositories.{repo_index}.type", "duplicate-repository-type", f"repository type '{repository_type}' appears more than once"))
                    seen_types.add(repository_type)

        for name in sorted(referenced_profiles):
            config = auth_config.get(name)
            if not isinstance(config, dict) or config.get("authMethod") == "anonymous":
                continue
            roles = config.get("accessRoles")
            if not isinstance(roles, dict) or not roles.get("read"):
                issues.append(ValidationIssue(f"authConfig.{name}.accessRoles.read", "missing-read-role", "a non-anonymous auth profile used by a registry entry needs a read credId"))
        return issues


def _error_path(error) -> str:
    json_path = getattr(error, "json_path", None)
    if isinstance(json_path, str) and json_path:
        return json_path
    return ".".join(str(part) for part in error.absolute_path) or "$"


def _error_sort_key(error) -> tuple:
    return _error_path(error), error.message
