import logging
import threading

from collections.abc import Callable

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.credentials import RegistryCredentials
from qubership_pipelines_common_library.v2.appregdef_client.model.defs import AuthConfig, RegistryDefinition
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError
from qubership_pipelines_common_library.v2.appregdef_client.utils.cloud_auth import CloudAuthResolver

logger = logging.getLogger(__name__)


class RegistryAuthResolver:
    """Build HTTP auth and cloud credentials for a RegistryDefinition from REGISTRY_CREDENTIALS."""

    def __init__(self, credentials: RegistryCredentials = None):
        self._credentials = credentials
        self._auth_cache: dict[tuple[str, str, str], httpx.BasicAuth] = {}
        self._credentials_cache: dict[tuple[str, str, str], object] = {}
        self._cache_lock = threading.Lock()
        self._cloud_auth = CloudAuthResolver(self._payload, self._credentials_document)
        self._handlers = {
            "anonymous": self._anonymous,
            "userPass": self._user_pass,
            **{auth_method: self._cloud_basic_auth for auth_method in self._cloud_auth.auth_methods()},
        }

    def resolve(self, reg_def: RegistryDefinition, access_role: str) -> httpx.BasicAuth | None:
        """Return the auth for a download, or None when the registry is anonymous."""
        # V1
        if reg_def.maven_config is not None:
            if not reg_def.credentials_id:
                logger.debug("Registry '%s' uses v1 mavenConfig with anonymous access", reg_def.name)
                return None
            return self._v1_user_pass(reg_def, access_role)

        # V2
        maven_registry = reg_def.entry_or_raise("mavenDD")
        profile_name = maven_registry.auth_config
        auth_config = reg_def.auth_config.get(profile_name)
        if auth_config is None:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' references unknown auth config '{profile_name}'")
        handler = self._handlers.get(auth_config.auth_method)
        if handler is None:
            supported = list(self._handlers)
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses authMethod '{auth_config.auth_method}'; supported methods are {', '.join(supported)}")
        return handler(reg_def, auth_config, profile_name, access_role)

    def _anonymous(self, reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str, access_role: str) -> None:
        logger.debug("Registry '%s' uses anonymous access", reg_def.name)

    def _user_pass(self, reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str, access_role: str) -> httpx.BasicAuth:
        def build_auth():
            username, password = self.user_pass_credentials(reg_def, auth_config, profile_name, access_role)
            logger.debug("Registry '%s' uses userPass with access role '%s'", reg_def.name, access_role)
            return httpx.BasicAuth(username, password)

        return self._cached_auth(reg_def, profile_name, access_role, build_auth)

    def user_pass_credentials(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                              profile_name: str, access_role: str) -> tuple[str, str]:
        cred_id, payload = self._payload(reg_def, auth_config, profile_name, access_role)
        return self._credentials_from_payload(reg_def, cred_id, payload)

    def _credentials_from_payload(self, reg_def: RegistryDefinition, cred_id: str, payload: dict[str, str]) -> tuple[str, str]:
        username, password = payload.get("username"), payload.get("password")
        if not username or password is None:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' needs username and password")
        return username, password

    def _v1_user_pass(self, reg_def: RegistryDefinition, access_role: str) -> httpx.BasicAuth:
        def build_auth():
            payload = self._credentials_document().payload(reg_def.name, reg_def.credentials_id)
            username, password = self._credentials_from_payload(reg_def, reg_def.credentials_id, payload)
            logger.debug("Registry '%s' uses v1 credentialsId '%s' with basic auth", reg_def.name, reg_def.credentials_id)
            return httpx.BasicAuth(username, password)

        return self._cached_auth(reg_def, reg_def.credentials_id, access_role, build_auth)

    def credentials_object(self, reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str, access_role: str):
        """Return the cloud credentials object for an auth profile, obtaining any token it needs."""
        if not self._cloud_auth.supports(auth_config.auth_method):
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{profile_name}' uses authMethod '{auth_config.auth_method}'; provider creation requires credentials")
        return self._cached_credentials(
            reg_def, profile_name, access_role,
            lambda: self._cloud_auth.credentials_object(reg_def, auth_config, profile_name, access_role))

    def _cloud_basic_auth(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                          profile_name: str, access_role: str) -> httpx.BasicAuth:
        return self._cached_auth(
            reg_def, profile_name, access_role,
            lambda: self._cloud_auth.basic_auth(reg_def, auth_config, profile_name, access_role))

    def _cached_auth(self, reg_def: RegistryDefinition, profile_name: str, access_role: str, build_auth) -> httpx.BasicAuth:
        return self._cached(self._auth_cache, (reg_def.name, profile_name, access_role), build_auth, "auth")

    def _cached_credentials(self, reg_def: RegistryDefinition, profile_name: str, access_role: str, build_credentials: Callable[[], object]) -> object:
        return self._cached(self._credentials_cache, (reg_def.name, profile_name, access_role), build_credentials, "cloud credentials")

    def _cached(self, cache: dict, key: tuple[str, str, str], build: Callable, label: str):
        with self._cache_lock:
            cached = cache.get(key)
        if cached is not None:
            logger.debug("Reusing cached %s for registry '%s' access role '%s'", label, key[0], key[2])
            return cached
        value = build()
        with self._cache_lock:
            cache[key] = value
        return value

    def _payload(self, reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str, access_role: str) -> tuple[str, dict[str, str]]:
        cred_id = auth_config.access_roles.get(access_role)
        if not cred_id:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' has no accessRoles.{access_role} for auth profile '{profile_name}'")
        return cred_id, self._credentials_document().payload(reg_def.name, cred_id)

    def _credentials_document(self) -> RegistryCredentials:
        if self._credentials is None:
            from qubership_pipelines_common_library.v2.secret_manager.providers.multi_store_provider import MultiStoreProvider
            from qubership_pipelines_common_library.v2.secret_manager.secret_manager import SecretManager
            self._credentials = RegistryCredentials.from_env(secret_manager=SecretManager(secret_provider=MultiStoreProvider()))
        return self._credentials
