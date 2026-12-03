import logging
import shutil

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import git
import pytest

from git.remote import PushInfo

from helpers import (
    FIXTURES,
    FakeHttp,
    appdef,
    client_with_aws_registry,
    copy_storage,
    regdef,
    v1_regdef_with_nulls,
)
from qubership_pipelines_common_library.v2.appregdef_client.client import AppRegDefClient
from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import ApplicationDefinition
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    AppRegDefError,
    DefinitionAlreadyExistsError,
    DefinitionNotFoundError,
    GitOperationError,
    ValidationError,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import KIND_APP_DEF, KIND_REG_DEF
from qubership_pipelines_common_library.v2.appregdef_client.utils.git_workspace import _with_auth
from qubership_pipelines_common_library.v2.appregdef_client.utils.repository import LocalDefinitionsRepository


class TestReads:

    def test_resolve_joins_appdef_and_regdef(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        application = client.resolve("demo-app")
        assert application.name == "demo-app"
        assert application.registry_definition.name == "demo-registry"
        entry = application.registry_definition.entry("mavenDD")
        assert entry.repository("release").url == "https://example.invalid/maven-releases"

    def test_get_missing_definition_raises(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(DefinitionNotFoundError, match="ApplicationDefinition 'absent'"):
            client.get_appdef("absent")

    def test_legacy_regdef_v1_without_kind_or_version_is_accepted(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        registry = client.get_regdef("legacy-registry")
        assert registry.name == "legacy-registry"
        assert registry.version is None
        assert registry.auth_config == {}
        assert registry.registries == ()

    def test_legacy_appdef_without_kind_is_accepted(self, tmp_path):
        storage = copy_storage(tmp_path)
        data = appdef("legacy-app")
        data.pop("kind")
        LocalDefinitionsRepository(storage).write(KIND_APP_DEF, "legacy-app", data)
        client = AppRegDefClient.open_local(storage)
        assert client.get_appdef("legacy-app").name == "legacy-app"

    def test_repository_list_ignores_yml_files(self, tmp_path):
        storage = copy_storage(tmp_path)
        (storage / "AppDefs" / "ignored.yml").write_text(
            "kind: ApplicationDefinition\nname: ignored\n", encoding="utf-8")
        names = LocalDefinitionsRepository(storage).list(KIND_APP_DEF)
        assert "demo-app" in names
        assert "ignored" not in names

    def test_open_local_with_custom_definition_dirs(self, tmp_path):
        appdefs_dir = tmp_path / "apps"
        regdefs_dir = tmp_path / "regs"
        client = AppRegDefClient.open_local(appdefs_dir=appdefs_dir, regdefs_dir=regdefs_dir)
        client.create_regdef(regdef("custom-registry"))
        client.create_appdef(appdef("custom-app", registry_name="custom-registry"))
        assert (appdefs_dir / "custom-app.yaml").is_file()
        assert (regdefs_dir / "custom-registry.yaml").is_file()
        assert client.path is None
        assert client.resolve("custom-app").registry_definition.name == "custom-registry"

    def test_open_local_requires_both_custom_directories(self, tmp_path):
        with pytest.raises(AppRegDefError, match="both appdefs_dir and regdefs_dir"):
            AppRegDefClient.open_local(appdefs_dir=tmp_path / "apps")

    def test_open_local_rejects_root_with_custom_directories(self, tmp_path):
        with pytest.raises(AppRegDefError, match="not both"):
            AppRegDefClient.open_local(
                tmp_path,
                appdefs_dir=tmp_path / "apps",
                regdefs_dir=tmp_path / "regs",
            )


class TestWrites:

    def test_create_appdef_writes_the_file_and_returns_the_model(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        created = client.create_appdef(appdef("new-app"))
        assert created.name == "new-app"
        assert (storage / "AppDefs" / "new-app.yaml").is_file()
        assert client.get_appdef("new-app").registry_name == "demo-registry"

    def test_create_appdef_rejects_an_existing_name(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        client.create_appdef(appdef("new-app"))
        with pytest.raises(DefinitionAlreadyExistsError, match="'new-app' already exists"):
            client.create_appdef(appdef("new-app"))

    def test_update_appdef_requires_an_existing_file(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(DefinitionNotFoundError, match="ApplicationDefinition 'new-app'"):
            client.update_appdef(appdef("new-app"))

    def test_update_appdef_replaces_the_stored_definition(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        client.create_appdef(appdef("new-app"))
        updated = appdef("new-app")
        updated["supportParallelDeploy"] = True
        client.update_appdef(updated)
        assert client.get_appdef("new-app").raw["supportParallelDeploy"] is True

    def test_create_accepts_a_model_object(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        created = client.create_appdef(ApplicationDefinition.from_dict(appdef("model-app")))
        assert created.name == "model-app"
        assert client.get_appdef("model-app").artifact_id == "model-app"

    def test_definition_names_allow_spaces_uppercase_and_underscores(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        name = "QIP App_1"
        created = client.create_appdef(appdef(name))
        assert created.name == name
        assert (storage / "AppDefs" / f"{name}.yaml").is_file()
        assert client.get_appdef(name).name == name

    def test_create_appdef_does_not_write_a_model_invalid_definition(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        data = appdef("bad-app")
        data["registryName"] = ""
        with pytest.raises(ValidationError, match="registryName"):
            client.create_appdef(data)
        assert not (storage / "AppDefs" / "bad-app.yaml").exists()

    @pytest.mark.parametrize("delete_method,get_method,folder,name", [
        ("delete_appdef", "get_appdef", "AppDefs", "demo-app"),
        ("delete_regdef", "get_regdef", "RegDefs", "demo-registry"),
    ])
    def test_delete_removes_the_file(self, tmp_path, delete_method, get_method, folder, name):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        getattr(client, delete_method)(name)
        assert not (storage / folder / f"{name}.yaml").exists()
        with pytest.raises(DefinitionNotFoundError):
            getattr(client, get_method)(name)

    def test_delete_missing_definition_raises(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(DefinitionNotFoundError, match="ApplicationDefinition 'absent'"):
            client.delete_appdef("absent")

    def test_writes_log_create_update_and_delete(self, tmp_path, caplog):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        with caplog.at_level(logging.INFO):
            client.create_appdef(appdef("logged-app"))
            updated = appdef("logged-app")
            updated["supportParallelDeploy"] = True
            client.update_appdef(updated)
            client.delete_appdef("logged-app")
        messages = [record.getMessage() for record in caplog.records]
        for message in (
            "Creating ApplicationDefinition 'logged-app'",
            "Updating ApplicationDefinition 'logged-app'",
            "Deleting ApplicationDefinition 'logged-app'",
        ):
            assert message in messages
        assert not any(message.startswith(("Created ", "Updated ", "Deleted ")) for message in messages)


class TestValidation:

    def test_create_regdef_rejects_an_unknown_auth_reference(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(ValidationError) as error:
            client.create_regdef(regdef(auth_ref="missing-auth"))
        codes = {issue.code for issue in error.value.issues}
        assert "unknown-auth-config" in codes

    def test_create_regdef_rejects_duplicate_repository_types(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        repositories = [
            {"type": "release", "url": "https://example.invalid/one"},
            {"type": "release", "url": "https://example.invalid/two"},
        ]
        with pytest.raises(ValidationError) as error:
            client.create_regdef(regdef(repositories=repositories))
        codes = {issue.code for issue in error.value.issues}
        assert "duplicate-repository-type" in codes

    def test_create_regdef_rejects_duplicate_artifact_types(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        data = regdef("duplicate-artifact-registry")
        data["registries"].append({
            "artifactType": "mavenDD",
            "authConfig": "demo-auth",
            "repositories": [{"type": "release", "url": "https://example.invalid/other"}],
        })
        with pytest.raises(ValidationError) as error:
            client.create_regdef(data)
        codes = {issue.code for issue in error.value.issues}
        assert "duplicate-artifact-type" in codes

    def test_create_aws_secret_registry_requires_aws_domain(self, tmp_path):
        storage = copy_storage(tmp_path)
        credentials = RegistryCredentials({"data": {"aws-registry": {}}})
        with pytest.raises(ValidationError, match="awsDomain.*required"):
            client_with_aws_registry(storage, FakeHttp({}), credentials, remove_fields=("awsDomain",))

    def test_validate_all_logs_start_and_summary(self, tmp_path, caplog):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with caplog.at_level(logging.INFO):
            client.validate_all()
        messages = [record.getMessage() for record in caplog.records]
        assert f"Validating AppRegDef storage repository '{client.path}'" in messages
        assert "Validation finished: 1 appdef(s), 2 regdef(s), 0 issue(s)" in messages

    def test_validate_all_uses_custom_dirs_in_issue_paths(self, tmp_path):
        appdefs_dir = tmp_path / "apps"
        regdefs_dir = tmp_path / "regs"
        appdefs_dir.mkdir()
        regdefs_dir.mkdir()
        (appdefs_dir / "broken.yaml").write_text("name: [unclosed\n", encoding="utf-8")
        report = AppRegDefClient.open_local(
            appdefs_dir=appdefs_dir, regdefs_dir=regdefs_dir).validate_all()
        assert any(str(appdefs_dir) in str(issue) for issue in report.issues)

    def test_validate_all_reports_an_appdef_with_an_unknown_registry(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        client.create_appdef(appdef("ghost-app", registry_name="ghost-registry"))
        report = client.validate_all()
        codes = {issue.code for issue in report.issues}
        assert "unknown-registry" in codes

    def test_validate_all_collects_issues_from_every_broken_file(self, tmp_path):
        storage = copy_storage(tmp_path)
        (storage / "AppDefs" / "broken-yaml.yaml").write_text("name: [unclosed\n", encoding="utf-8")
        (storage / "AppDefs" / "missing-fields.yaml").write_text(
            "kind: ApplicationDefinition\nname: missing-fields\n", encoding="utf-8")
        (storage / "AppDefs" / "ghost-registry.yaml").write_text(
            'kind: ApplicationDefinition\nname: ghost-registry\nregistryName: nope\ngroupId: g\n'
            'artifactId: a\nsupportParallelDeploy: false\ndeployParameters: {}\n'
            'technicalConfigurationParameters: {}\n', encoding="utf-8")
        (storage / "RegDefs" / "bad-auth.yaml").write_text(
            'kind: RegistryDefinition\nversion: v2\nname: bad-auth\nauthConfig:\n  x:\n'
            '    provider: artifactory\n    authMethod: userPass\nregistries:\n'
            '  - artifactType: maven\n    authConfig: missing\n    repositories:\n'
            '      - type: release\n        url: https://example.invalid/maven\n', encoding="utf-8")

        report = AppRegDefClient.open_local(storage).validate_all()

        assert not report.is_valid
        listed = "\n".join(str(issue) for issue in report.issues)
        for filename in ("broken-yaml.yaml", "missing-fields.yaml", "ghost-registry.yaml", "bad-auth.yaml"):
            assert filename in listed

    def test_validate_all_continues_after_an_unexpected_failure(self, tmp_path, monkeypatch):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        original = client._validator.validate
        visited = []

        def flaky(kind, data):
            visited.append(data.get("name"))
            if data.get("name") == "demo-app":
                raise RuntimeError("boom")
            return original(kind, data)

        monkeypatch.setattr(client._validator, "validate", flaky)
        report = client.validate_all()

        codes = {issue.code for issue in report.issues}
        assert "validation-error" in codes
        assert "legacy-registry" in visited

    def test_validation_error_lists_every_issue_on_its_own_line(self, tmp_path):
        client = AppRegDefClient.open_local(copy_storage(tmp_path))
        with pytest.raises(ValidationError) as error:
            client.create_appdef({"kind": "ApplicationDefinition", "name": "bad"})
        lines = str(error.value).splitlines()
        count = len(error.value.issues)
        assert count > 1
        assert lines[0] == f"{count} issue(s)"
        assert len(lines) == count + 1
        assert all(line.startswith("  - [") for line in lines[1:])

    def test_v1_regdef_accepts_null_config_fields(self, tmp_path):
        storage = copy_storage(tmp_path)
        LocalDefinitionsRepository(storage).write(
            KIND_REG_DEF, "null-config-registry", v1_regdef_with_nulls("null-config-registry"),
        )
        registry = AppRegDefClient.open_local(storage).get_regdef("null-config-registry")
        assert registry.maven_config.repository_domain_name is None
        assert registry.maven_config.keyed_repositories() == []

    def test_appdef_accepts_baseline_and_config(self, tmp_path):
        storage = copy_storage(tmp_path)
        client = AppRegDefClient.open_local(storage)
        payload = appdef("builder-app")
        payload["baseline"] = None
        payload["config"] = "some-config"
        client.create_appdef(payload)
        assert client.get_appdef("builder-app").raw["config"] == "some-config"

    def test_get_appdef_rejects_a_file_name_that_differs_from_the_def_name(self, tmp_path):
        storage = copy_storage(tmp_path)
        repository = LocalDefinitionsRepository(storage)
        repository.write(KIND_APP_DEF, "wrong-name", appdef("other-app"))
        client = AppRegDefClient.open_local(storage)
        with pytest.raises(ValidationError) as error:
            client.get_appdef("wrong-name")
        codes = {issue.code for issue in error.value.issues}
        assert "name-mismatch" in codes

    def test_get_appdef_reports_a_model_parse_error_as_a_validation_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "qubership_pipelines_common_library.v2.appregdef_client.utils.validator._load_schema",
            lambda kind, major: {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object"},
        )
        storage = copy_storage(tmp_path)
        repository = LocalDefinitionsRepository(storage)
        repository.write(KIND_APP_DEF, "incomplete-app",
                         {"kind": "ApplicationDefinition", "name": "incomplete-app"})
        client = AppRegDefClient.open_local(storage)
        with pytest.raises(ValidationError) as error:
            client.get_appdef("incomplete-app")
        codes = {issue.code for issue in error.value.issues}
        assert "invalid-definition" in codes

    def test_get_regdef_reports_a_missing_schema_for_an_unsupported_version(self, tmp_path):
        storage = copy_storage(tmp_path)
        data = regdef("future-registry")
        data["version"] = "3.0"
        LocalDefinitionsRepository(storage).write(KIND_REG_DEF, data["name"], data)
        client = AppRegDefClient.open_local(storage)
        with pytest.raises(ValidationError) as error:
            client.get_regdef("future-registry")
        codes = {issue.code for issue in error.value.issues}
        assert "schema-not-found" in codes

    def test_the_old_2_0_version_spelling_is_rejected(self, tmp_path):
        storage = copy_storage(tmp_path)
        data = regdef("old-version-registry")
        data["version"] = "2.0"
        LocalDefinitionsRepository(storage).write(KIND_REG_DEF, data["name"], data)
        client = AppRegDefClient.open_local(storage)
        with pytest.raises(ValidationError) as error:
            client.get_regdef("old-version-registry")
        codes = {issue.code for issue in error.value.issues}
        assert "schema" in codes

    def test_definition_names_reject_path_traversal(self, tmp_path):
        repository = LocalDefinitionsRepository(copy_storage(tmp_path))
        with pytest.raises(AppRegDefError, match="Invalid definition name"):
            repository.def_path(KIND_APP_DEF, "../evil")


class TestGit:

    def test_open_repo_commits_and_pushes_a_new_appdef(self, tmp_path):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))
        try:
            client.create_appdef(appdef("pushed-app"))
        finally:
            client.close()
        content = git.Repo(remote).git.show("main:AppDefs/pushed-app.yaml")
        assert "pushed-app" in content

    def test_open_repo_removes_its_temporary_clone_on_close(self, tmp_path):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", author=("Test", "test@example.com"))
        clone_path = client.path
        assert clone_path.is_dir()
        client.close()
        assert not clone_path.exists()

    def test_open_repo_commits_and_pushes_a_deleted_appdef(self, tmp_path):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))
        try:
            client.delete_appdef("demo-app")
        finally:
            client.close()
        tree = git.Repo(remote).git.ls_tree("main", "AppDefs")
        assert "demo-app.yaml" not in tree

    def test_commit_and_push_pushes_when_there_is_nothing_to_commit(self, tmp_path, monkeypatch):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))
        try:
            calls = []
            monkeypatch.setattr(client._git, "_push_with_rebase", lambda: calls.append(True))
            client._git.commit_and_push([client.path / "AppDefs" / "demo-app.yaml"], "no-op")
            assert calls == [True]
        finally:
            client.close()

    def test_push_rejection_flags_raise_after_retries(self, tmp_path, monkeypatch):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))

        class RejectedRemote:
            def push(self, refspec):
                return [SimpleNamespace(flags=PushInfo.REJECTED)]

        @contextmanager
        def rejected_remote():
            yield RejectedRemote()

        try:
            monkeypatch.setattr(client._git, "_remote", rejected_remote)
            monkeypatch.setattr(client._git, "_rebase_on_remote", lambda: None)
            with pytest.raises(GitOperationError, match="failed after 3 attempts"):
                client._git._push_with_rebase()
        finally:
            client.close()

    def test_commit_and_push_logs_a_successful_push(self, tmp_path, caplog):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))
        try:
            with caplog.at_level(logging.INFO):
                client.create_appdef(appdef("logged-push-app"))
        finally:
            client.close()
        messages = [record.getMessage() for record in caplog.records]
        assert any(message.startswith("Pushed commit ") and "logged-push-app" in message for message in messages)

    def test_commit_and_push_logs_nothing_to_push(self, tmp_path, caplog):
        remote = seed_remote(tmp_path)
        client = AppRegDefClient.open_remote(str(remote), ref="main", workdir=tmp_path / "clone",
                                             author=("Test", "test@example.com"))
        try:
            path = client.path / "AppDefs" / "demo-app.yaml"
            with caplog.at_level(logging.INFO):
                client._git.commit_and_push([path], "no-op")
        finally:
            client.close()
        messages = [record.getMessage() for record in caplog.records]
        assert any(message.startswith("Nothing to commit or push") and "demo-app.yaml" in message
                   for message in messages)

    def test_git_auth_is_injected_into_the_remote_url_and_quoted(self):
        url = _with_auth(
            "https://git.example.com/group/defs.git",
            {"username": "user@example.com", "password": "p@ss word"},
        )
        assert url == "https://user%40example.com:p%40ss%20word@git.example.com/group/defs.git"

    def test_git_auth_rejects_an_ssh_url(self):
        with pytest.raises(GitOperationError, match="http"):
            _with_auth(
                "git@git.example.com:group/defs.git",
                {"username": "user", "password": "secret"},
            )


def seed_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    git.Repo.init(remote, bare=True)
    seed = tmp_path / "seed"
    repo = git.Repo.init(seed)
    shutil.copytree(FIXTURES, seed, dirs_exist_ok=True)
    repo.git.add(all=True)
    actor = git.Actor("Seed", "seed@example.com")
    repo.index.commit("Seed the defs repository", author=actor, committer=actor)
    repo.git.branch("-M", "main")
    repo.create_remote("origin", str(remote))
    repo.remotes.origin.push("main:main")
    git.Repo(remote).git.symbolic_ref("HEAD", "refs/heads/main")
    return remote
