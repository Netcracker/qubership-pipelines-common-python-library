import os
import tempfile

from pathlib import Path

import yaml

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import (
    AppRegDefError,
    DefinitionNotFoundError,
    DefinitionParseError,
)
from qubership_pipelines_common_library.v2.appregdef_client.model.layout import (
    KIND_APP_DEF,
    KIND_REG_DEF,
    defs_folder,
    validate_def_name,
)


class LocalDefinitionsRepository:
    """File access to a definitions repository checkout, laid out as AppDefs/ and RegDefs/."""

    def __init__(self, root: str | Path | None = None, appdefs_dir: str | Path | None = None, regdefs_dir: str | Path | None = None):
        if root is not None and (appdefs_dir is not None or regdefs_dir is not None):
            raise AppRegDefError("Pass either root or appdefs_dir and regdefs_dir, not both")
        if root is None and (appdefs_dir is None or regdefs_dir is None):
            raise AppRegDefError("Pass either root or both appdefs_dir and regdefs_dir")
        self.root = Path(root) if root is not None else None
        if self.root is not None:
            self._dirs = {defs_folder(kind): self.root / defs_folder(kind) for kind in (KIND_APP_DEF, KIND_REG_DEF)}
        else:
            self._dirs = {defs_folder(KIND_APP_DEF): Path(appdefs_dir), defs_folder(KIND_REG_DEF): Path(regdefs_dir)}

    def defs_dir(self, kind: str) -> Path:
        """Return the folder that stores one definition kind."""
        return self._dirs[defs_folder(kind)]

    def defs_label(self, kind: str, name: str = None) -> str:
        """Return the folder or definition path used in validation messages."""
        if self.root is not None:
            folder = defs_folder(kind)
            return folder if name is None else f"{folder}/{validate_def_name(name)}.yaml"
        return str(self.defs_dir(kind)) if name is None else str(self.def_path(kind, name))

    @property
    def location(self) -> str:
        if self.root is not None:
            return str(self.root)
        return " and ".join(str(path) for path in self._dirs.values())

    def def_path(self, kind: str, name: str) -> Path:
        """Return the file path of a definition."""
        return self.defs_dir(kind) / f"{validate_def_name(name)}.yaml"

    def exists(self, kind: str, name: str) -> bool:
        """Report whether a definition file exists."""
        return self.def_path(kind, name).is_file()

    def list(self, kind: str) -> list[str]:
        """Return the names of all definitions of one kind, sorted."""
        folder = self.defs_dir(kind)
        if not folder.is_dir():
            return []
        names = {path.stem for path in folder.iterdir() if path.is_file() and path.suffix == ".yaml"}
        return sorted(names)

    def read(self, kind: str, name: str) -> dict:
        """Read and parse one definition. Raises DefinitionNotFoundError when absent."""
        path = self.def_path(kind, name)
        if not path.is_file():
            raise DefinitionNotFoundError(kind, name)
        return self._load_yaml(path)

    def write(self, kind: str, name: str, data: dict) -> Path:
        """Write one definition atomically to its canonical file path."""
        if not isinstance(data, dict):
            raise DefinitionParseError(str(self.def_path(kind, name)), "the definition must be a mapping")
        path = self.def_path(kind, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.remove(temp_name)
        return path

    def delete(self, kind: str, name: str) -> Path:
        """Delete one definition and return its former path."""
        path = self.def_path(kind, name)
        if not path.is_file():
            raise DefinitionNotFoundError(kind, name)
        path.unlink()
        return path

    @staticmethod
    def _load_yaml(path: Path) -> dict:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            raise DefinitionParseError(str(path), str(error)) from error
        if not isinstance(data, dict):
            raise DefinitionParseError(str(path), "the definition must be a mapping")
        return data
