import re

from pathlib import Path

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError

KIND_APP_DEF = "ApplicationDefinition"
KIND_REG_DEF = "RegistryDefinition"

DD_FILENAME = "dd.json"
SD_FILENAME = "sd.yaml"

DEFS_FOLDERS = {
    KIND_APP_DEF: "AppDefs",
    KIND_REG_DEF: "RegDefs",
}

SCHEMA_FOLDERS = {
    KIND_APP_DEF: "appdef",
    KIND_REG_DEF: "regdef",
}

def defs_folder(kind: str) -> str:
    """Return the repository folder that stores one object kind."""
    if kind not in DEFS_FOLDERS:
        raise AppRegDefError(f"Unknown definition kind '{kind}'")
    return DEFS_FOLDERS[kind]


def schema_folder(kind: str) -> str:
    """Return the package folder that stores the bundled schema of one object kind."""
    if kind not in SCHEMA_FOLDERS:
        raise AppRegDefError(f"Unknown definition kind '{kind}'")
    return SCHEMA_FOLDERS[kind]


def schema_major(version) -> int | None:
    """Map a definition version to its schema major, or None when it cannot be parsed."""
    if version is None:
        return 1
    if isinstance(version, (int, float)):
        version = str(version)
    match = re.match(r"^v?(\d+)", str(version).strip())
    if not match:
        return None
    return int(match.group(1))


def resolve_directory_path(target: str | Path, app_name: str, version: str, is_sd: bool) -> Path:
    """Return the file path under a target directory."""
    default_name = SD_FILENAME if is_sd else DD_FILENAME
    return Path(target) / app_name / version / default_name


def resolve_target_path(target: str | Path, app_name: str, version: str, is_sd: bool) -> Path:
    """Return the file path a download writes to."""
    path = Path(target)
    is_directory = path.is_dir() or (not path.exists() and (str(target).endswith(("/", "\\")) or not path.suffix))
    if is_directory:
        return resolve_directory_path(path, app_name, version, is_sd)
    return path


def validate_def_name(name: str) -> str:
    """Return the name unchanged when it can be used as a single file name.
    Path separators, parent-directory names, and control characters are refused.
    """
    if not isinstance(name, str) or not name.strip():
        raise AppRegDefError("Invalid definition name: the name must be a non-empty string")
    if name in (".", "..") or "/" in name or "\\" in name or any(ord(char) < 32 for char in name):
        raise AppRegDefError(f"Invalid definition name '{name}': it must be a single file name")
    return name
