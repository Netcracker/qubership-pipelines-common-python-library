import base64
import os

import yaml

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError

REGISTRY_CREDENTIALS_ENV = "REGISTRY_CREDENTIALS"


class RegistryCredentials:
    """Credential payloads from the REGISTRY_CREDENTIALS document.

    Values may be literal strings or ``ref+*://`` references, which are resolved through the
    supplied secret manager on first use. The document shape is
    ``data.<registryName>.<credId>.<payload>``.
    """

    def __init__(self, document: dict, secret_manager=None):
        self._document = document
        self._secret_manager = secret_manager
        self._resolved = {}

    @classmethod
    def from_env(cls, variable: str = REGISTRY_CREDENTIALS_ENV, secret_manager=None) -> "RegistryCredentials":
        """Load the document (or its base64 encoding) from an environment variable."""
        raw = os.getenv(variable)
        if not raw:
            raise AppRegDefError(f"{variable} is not set")
        return cls(_load_document(raw, variable), secret_manager)

    def payload(self, registry_name: str, cred_id: str) -> dict[str, str]:
        """Return the payload for a registry and credId, with references resolved."""
        data = self._document.get("data")
        if not isinstance(data, dict):
            raise AppRegDefError("REGISTRY_CREDENTIALS has no 'data' mapping")
        registry = data.get(registry_name)
        if not isinstance(registry, dict):
            raise AppRegDefError(f"REGISTRY_CREDENTIALS has no payloads for registry '{registry_name}'")
        payload = registry.get(cred_id)
        if not isinstance(payload, dict):
            raise AppRegDefError(f"REGISTRY_CREDENTIALS has no credId '{cred_id}' for registry '{registry_name}'")
        return {field: self._resolve(value, registry_name, cred_id, field) for field, value in payload.items()}

    def _resolve(self, value, registry_name: str, cred_id: str, field: str) -> str:
        if not isinstance(value, str):
            raise AppRegDefError(f"Credential field '{field}' for registry '{registry_name}' credId '{cred_id}' must be a string")
        if not value.startswith("ref+"):
            return value
        if value in self._resolved:
            return self._resolved[value]
        if self._secret_manager is None:
            raise AppRegDefError(f"Credential field '{field}' for registry '{registry_name}' credId '{cred_id}' is a secret reference; no secret manager is configured")
        resolved = self._secret_manager.read_secret(value)
        if resolved is None:
            raise AppRegDefError(f"Secret reference for registry '{registry_name}' credId '{cred_id}' field '{field}' resolved to nothing")
        self._resolved[value] = resolved
        return resolved


def _load_document(raw: str, variable: str) -> dict:
    document, yaml_error = _parse_yaml(raw)
    if isinstance(document, dict):
        return document
    decoded = _decode_base64(raw)
    if decoded is not None:
        document, yaml_error = _parse_yaml(decoded)
        if isinstance(document, dict):
            return document
    if yaml_error is not None:
        raise AppRegDefError(f"{variable} is not valid YAML or base64-encoded YAML: {yaml_error}") from None
    raise AppRegDefError(f"{variable} must contain a mapping")


def _parse_yaml(raw: str) -> tuple[object, yaml.YAMLError | None]:
    try:
        return yaml.safe_load(raw), None
    except yaml.YAMLError as error:
        return None, error


def _decode_base64(raw: str) -> str | None:
    try:
        return base64.b64decode("".join(raw.split()), validate=True).decode("utf-8")
    except ValueError:
        return None
