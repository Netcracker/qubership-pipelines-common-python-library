import os
from enum import StrEnum
from qubership_pipelines_common_library.v2.artifacts_finder.model.credentials import Credentials
from qubership_pipelines_common_library.v2.artifacts_finder.model.credentials_provider import CloudCredentialsProvider
from qubership_pipelines_common_library.v2.utils.env_var_utils import EnvVarUtils


class HashicorpVaultCredentialsProvider(CloudCredentialsProvider):

    token: str = None
    username: str = None
    password: str = None
    jwt: str = None
    role: str = None
    _auth_type = None

    class AuthType(StrEnum):
        TOKEN = 'TOKEN'
        USERPASS = 'USERPASS'
        JWT = 'JWT'

    def with_token(self, token: str):
        self.token = token
        self.validate_mandatory_attrs(["token"])
        self._auth_type = self.AuthType.TOKEN
        return self

    def with_userpass(self, username: str, password: str):
        self.username = username
        self.password = password
        self.validate_mandatory_attrs(["username", "password"])
        self._auth_type = self.AuthType.USERPASS
        return self

    def with_jwt(self, jwt: str, role: str):
        self.jwt = jwt
        self.role = role
        self.validate_mandatory_attrs(["jwt", "role"])
        self._auth_type = self.AuthType.JWT
        return self

    def with_env_vars(self, prefix: str = ""):
        if token := os.getenv(f"{prefix}VAULT_TOKEN"):
            self.token = token
            self._auth_type = self.AuthType.TOKEN
            return self

        jwt_token = EnvVarUtils.get_from_env_or_file(f"{prefix}VAULT_JWT_TOKEN")
        role = os.getenv(f"{prefix}VAULT_ROLE")
        if jwt_token or role:
            if not jwt_token:
                raise ValueError(f"{prefix}VAULT_JWT_TOKEN must be set when {prefix}VAULT_ROLE is set")
            if not role:
                raise ValueError(f"{prefix}VAULT_ROLE must be set when {prefix}VAULT_JWT_TOKEN is set")
            self.jwt = jwt_token
            self.role = role
            self._auth_type = self.AuthType.JWT
            return self

        if username := os.getenv(f"{prefix}VAULT_USERNAME"):
            self.username = username
            self.password = EnvVarUtils.get_from_env_or_file(f"{prefix}VAULT_PASSWORD")
            self._auth_type = self.AuthType.USERPASS
            return self

        raise ValueError(
            f"Could not find required environment variables ({prefix}VAULT_TOKEN, "
            f"{prefix}VAULT_JWT_TOKEN with {prefix}VAULT_ROLE, or {prefix}VAULT_USERNAME)"
        )

    def get_credentials(self) -> Credentials:
        if self._auth_type is None:
            raise ValueError("Need to initialize this provider with AuthType via .with_*auth_type* method first!")
        return Credentials(
            token=self.token,
            username=self.username,
            password=self.password,
            jwt=self.jwt,
            role=self.role,
        )
