import base64
import logging

from collections.abc import Callable

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.defs import AuthConfig, RegistryDefinition
from qubership_pipelines_common_library.v2.appregdef_client.model.errors import AppRegDefError

logger = logging.getLogger(__name__)


class CloudAuthResolver:
    """Build HTTP auth and artifacts_finder credentials for cloud auth profiles."""

    def __init__(self, payload: Callable[..., tuple[str, dict[str, str]]],
                 credentials_document: Callable[[], object]):
        self._payload = payload
        self._credentials_document = credentials_document
        self._families = {
            "oauth2": (self._validate_azure_maven, self._azure_credentials_provider, self._azure_basic_auth),
            "serviceAccount": (self._validate_gcp_maven, self._gcp_credentials_provider, self._gcp_basic_auth),
            "federation": (self._validate_gcp_maven, self._gcp_credentials_provider, self._gcp_basic_auth),
            "secret": (self._validate_aws_maven, self._aws_credentials_provider, self._aws_basic_auth),
            "assumeRole": (self._validate_aws_maven, self._aws_credentials_provider, self._aws_basic_auth),
        }

    def auth_methods(self) -> tuple[str, ...]:
        """Return the supported auth methods, in dispatch order."""
        return tuple(self._families)

    def supports(self, auth_method: str) -> bool:
        """Return whether the auth method is a cloud auth method."""
        return auth_method in self._families

    def basic_auth(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                   profile_name: str, access_role: str) -> httpx.BasicAuth:
        """Build the HTTP Basic auth for a download."""
        validate, build_credentials, build_basic_auth = self._family(reg_def, auth_config.auth_method)
        validate(reg_def, auth_config, profile_name)
        credentials_provider = build_credentials(reg_def, auth_config, profile_name, access_role)
        return build_basic_auth(reg_def, auth_config, credentials_provider)

    def credentials_object(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                           profile_name: str, access_role: str):
        """Build the artifacts_finder credentials object for a provider."""
        validate, build_credentials, _ = self._family(reg_def, auth_config.auth_method)
        validate(reg_def, auth_config, profile_name)
        credentials_provider = build_credentials(reg_def, auth_config, profile_name, access_role)
        return self._obtain_token(reg_def, credentials_provider.get_credentials, "credentials for provider creation")

    def _family(self, reg_def: RegistryDefinition, auth_method: str):
        family = self._families.get(auth_method)
        if family is None:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses authMethod '{auth_method}'; it is not a cloud auth method")
        return family

    @staticmethod
    def _obtain_token(reg_def: RegistryDefinition, fetch_token: Callable, description: str):
        try:
            return fetch_token()
        except Exception as error:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' could not obtain {description}: {error}") from error

    def _aws_basic_auth(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                        credentials_provider) -> httpx.BasicAuth:
        token = self._obtain_token(
            reg_def,
            lambda: credentials_provider.get_codeartifact_authorization_token(auth_config.aws_domain),
            "a CodeArtifact authorization token",
        )
        logger.debug("Registry '%s' uses AWS CodeArtifact %s credentials for domain '%s'", reg_def.name, auth_config.auth_method, auth_config.aws_domain)
        return httpx.BasicAuth("aws", token)

    def _aws_credentials_provider(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                                  profile_name: str, access_role: str):
        cred_id, payload = self._payload(reg_def, auth_config, profile_name, access_role)
        if auth_config.auth_method == "assumeRole":
            role_arn = payload.get("roleArn")
            if not role_arn:
                raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' needs roleArn")
            source_cred_id = auth_config.aws_source_credentials_id
            if not source_cred_id:
                raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{profile_name}' needs awsSourceCredentialsId")
            source_payload = self._credentials_document().payload(reg_def.name, source_cred_id)
            source_access_key = source_payload.get("accessKeyId")
            source_secret_key = source_payload.get("secretAccessKey")
            if not source_access_key or not source_secret_key:
                raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' awsSourceCredentialsId '{source_cred_id}' needs accessKeyId and secretAccessKey")
            kwargs = {
                "access_key": source_access_key,
                "secret_key": source_secret_key,
                "region_name": auth_config.aws_region,
                "role_arn": role_arn,
                "session_token": source_payload.get("sessionToken"),
            }
            if auth_config.aws_role_session_prefix:
                kwargs["role_session_name"] = auth_config.aws_role_session_prefix
            return self._aws_provider().with_assume_role(**kwargs)

        access_key = payload.get("accessKeyId")
        secret_key = payload.get("secretAccessKey")
        if not access_key or not secret_key:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' needs accessKeyId and secretAccessKey")
        return self._aws_provider().with_direct_credentials(
            access_key=access_key,
            secret_key=secret_key,
            region_name=auth_config.aws_region,
            session_token=payload.get("sessionToken"),
        )

    @staticmethod
    def _validate_aws_maven(reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str) -> None:
        if auth_config.provider != "aws":
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses authMethod '{auth_config.auth_method}' with provider '{auth_config.provider}'; it is supported only for aws")
        service = auth_config.aws_service or "codeArtifact"
        if service != "codeArtifact":
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses awsService '{service}'; " "only codeArtifact is supported for Maven downloads")
        if not auth_config.aws_region:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{profile_name}' needs awsRegion")
        if not auth_config.aws_domain:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{profile_name}' needs awsDomain")

    def _azure_basic_auth(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                          credentials_provider) -> httpx.BasicAuth:
        token = self._obtain_token(
            reg_def,
            lambda: credentials_provider.get_credentials().access_token,
            "an Azure access token",
        )
        logger.debug("Registry '%s' uses Azure OAuth2 credentials for tenant '%s'", reg_def.name, auth_config.azure_tenant_id)
        return httpx.BasicAuth("", token)

    def _azure_credentials_provider(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                                    profile_name: str, access_role: str):
        cred_id, payload = self._payload(reg_def, auth_config, profile_name, access_role)
        client_id = payload.get("clientId")
        client_secret = payload.get("clientSecret")
        if not client_id or not client_secret:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' needs clientId and clientSecret")
        AZURE_ARTIFACTS_DEFAULT_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
        return self._azure_provider().with_oauth2(
            tenant_id=auth_config.azure_tenant_id,
            client_id=client_id,
            client_secret=client_secret,
            target_resource=AZURE_ARTIFACTS_DEFAULT_RESOURCE,
            extra_params=auth_config.azure_oauth2_params,
        )

    @staticmethod
    def _validate_azure_maven(reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str) -> None:
        if auth_config.provider != "azure":
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses authMethod 'oauth2' with provider '{auth_config.provider}'; it is supported only for azure")
        service = auth_config.azure_service or "artifacts"
        if service != "artifacts":
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses azureService '{service}'; " "only artifacts is supported for Maven downloads")
        if not auth_config.azure_tenant_id:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' auth profile '{profile_name}' needs azureTenantId")

    def _gcp_basic_auth(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                        credentials_provider) -> httpx.BasicAuth:
        token = self._obtain_token(
            reg_def,
            lambda: credentials_provider.get_credentials().gcp_authorization_token,
            "a Google Cloud access token",
        )
        logger.debug("Registry '%s' uses GCP %s credentials", reg_def.name, auth_config.auth_method)
        return httpx.BasicAuth("oauth2accesstoken", token)

    def _gcp_credentials_provider(self, reg_def: RegistryDefinition, auth_config: AuthConfig,
                                  profile_name: str, access_role: str):
        if auth_config.auth_method == "federation":
            return self._gcp_federation_provider(reg_def, auth_config)
        cred_id, payload = self._payload(reg_def, auth_config, profile_name, access_role)
        secret = payload.get("secret")
        if not secret:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' needs secret")
        try:
            key_content = base64.b64decode("".join(secret.split()), validate=True).decode("utf-8")
        except ValueError as error:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' credId '{cred_id}' secret must be base64-encoded service account JSON: {error}") from error
        return self._gcp_provider().with_service_account_key(service_account_key_content=key_content, scopes=auth_config.gcp_scopes or None)

    def _gcp_federation_provider(self, reg_def: RegistryDefinition, auth_config: AuthConfig):
        params = auth_config.gcp_oidc_params
        audience = params.get("audience")
        if not audience:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' gcpOIDC.customParams.audience is required for federation")
        token_path = params.get("oidcTokenPath")
        if not token_path:
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' gcpOIDC.customParams.oidcTokenPath is required for federation")
        scope = params.get("scope")
        scopes = auth_config.gcp_scopes or (scope.split() if scope else None)
        return self._gcp_provider().with_oidc_creds(
            oidc_token_file_path=token_path,
            audience=audience,
            subject_token_type=params.get("subjectTokenType"),
            scopes=scopes,
            token_url=auth_config.gcp_oidc_url,
        )

    @staticmethod
    def _validate_gcp_maven(reg_def: RegistryDefinition, auth_config: AuthConfig, profile_name: str) -> None:
        if auth_config.provider != "gcp":
            raise AppRegDefError(f"RegistryDefinition '{reg_def.name}' uses authMethod '{auth_config.auth_method}' with provider '{auth_config.provider}'; it is supported only for gcp")

    @staticmethod
    def _aws_provider():
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.aws_credentials import AwsCredentialsProvider
        return AwsCredentialsProvider()

    @staticmethod
    def _azure_provider():
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.azure_credentials import AzureCredentialsProvider
        return AzureCredentialsProvider()

    @staticmethod
    def _gcp_provider():
        from qubership_pipelines_common_library.v2.artifacts_finder.auth.gcp_credentials import GcpCredentialsProvider
        return GcpCredentialsProvider()
