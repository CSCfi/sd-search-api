import base64
from typing import Literal
from urllib.parse import urljoin, urlparse

from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import Field, SecretStr, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from search_api.utils.log import LogFormat


class _SecretSettings(BaseSettings):
    """Settings that hold a secret.

    Validation errors leave out the input values. Otherwise every input value,
    the secret included, is shown when any of them fail validation.
    """

    model_config = SettingsConfigDict(hide_input_in_errors=True)


class DeploymentConfiguration(BaseSettings):
    """Deployment configuration."""

    DEPLOYMENT_TYPE: str = Field(
        description="Deployment name. Must match a domain registered in the deployment "
        "registry. Determines which fields are indexed."
    )
    DEPLOYMENT_ENV: Literal["prod", "test", "dev", "staging"] = Field(
        default="dev",
        description="Deployment environment.",
    )
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        description="Log level of the server. DEBUG level logs sensitive information "
        "including conversations with the AI model and must not be used "
        "in production.",
    )
    LOG_FORMAT: LogFormat = Field(
        default="TEXT",
        description="Server log format: 'TEXT' or 'JSON'.",
    )

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def upper_case_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("LOG_FORMAT", mode="before")
    @classmethod
    def upper_case_log_format(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


class DatabaseConfiguration(_SecretSettings):
    """PostgreSQL user who uses, but does not own, the tables."""

    POSTGRES_HOST: str = Field(description="PostgreSQL host.")
    POSTGRES_PORT: int = Field(default=5432, description="PostgreSQL port.")
    POSTGRES_DB: str = Field(description="PostgreSQL database name.")
    POSTGRES_USER: str = Field(
        default="sd_search_api",
        description="PostgreSQL user that uses, but does not own, the tables.",
    )
    POSTGRES_PASSWORD: SecretStr = Field(
        description="Password of the PostgreSQL user who uses, but does not own, "
        "the tables."
    )

    POSTGRES_POOL_MIN_SIZE: int = Field(
        default=2, description="Connections the pool keeps open."
    )
    POSTGRES_POOL_MAX_SIZE: int = Field(
        default=10, description="Connections the pool may open at once."
    )
    POSTGRES_POOL_MAX_LIFETIME: float = Field(
        default=3600.0,
        description="Seconds after which a pooled connection is replaced.",
    )
    POSTGRES_POOL_TIMEOUT: float = Field(
        default=5.0,
        description=(
            "Seconds a caller waits for a connection from the pool before failing."
        ),
    )


class DatabaseAdminConfiguration(_SecretSettings):
    """PostgreSQL user who owns, but does not use, the tables."""

    POSTGRES_ADMIN_USER: str = Field(
        default="sd_search_admin",
        description="PostgreSQL user who owns, but does not use, the tables.",
    )
    POSTGRES_ADMIN_PASSWORD: SecretStr = Field(
        description="Password of the PostgreSQL user who owns, but does not use, the tables."
    )


class OpenSearchConfiguration(_SecretSettings):
    """OpenSearch connection configuration."""

    OPENSEARCH_HOST: str = Field(description="OpenSearch host.")
    OPENSEARCH_PORT: int = Field(default=9200, description="OpenSearch port.")
    OPENSEARCH_USER: str = Field(
        default="sd_search_api",
        description="OpenSearch user of the application, with rights on its own "
        "indexes only.",
    )
    OPENSEARCH_PASSWORD: SecretStr = Field(description="OpenSearch password.")
    OPENSEARCH_VERIFY_CERTS: bool = Field(
        default=True,
        description="Verify the OpenSearch TLS certificate. Set to false only for "
        "a development OpenSearch with its demo certificates.",
    )
    OPENSEARCH_CA_CERTS: str | None = Field(
        default=None,
        description="Path to the CA certificates that verify the OpenSearch TLS "
        "certificate. If not set, the system CA certificates are used.",
    )


class OpenSearchAdminConfiguration(_SecretSettings):
    """OpenSearch admin user, who creates the application's user."""

    OPENSEARCH_ADMIN_USER: str = Field(
        default="admin",
        description="OpenSearch admin user, who creates the application's user.",
    )
    OPENSEARCH_ADMIN_PASSWORD: SecretStr = Field(
        description="Password of the OpenSearch admin user."
    )


class SnowstormConfiguration(BaseSettings):
    """Snowstorm SNOMED CT server configuration."""

    SNOWSTORM_URL: str = Field(description="Snowstorm SNOMED CT server base URL.")


class CacheConfiguration(BaseSettings):
    """In-memory cache configuration."""

    ONTOLOGY_CACHE_REFRESH: int = Field(
        default=300,
        description=(
            "Frequency (in seconds) to check whether the stored ontology changed."
        ),
    )
    TERM_CACHE_REFRESH: int = Field(
        default=300,
        description=(
            "Frequency (in seconds) to check whether an ontology's cached "
            "preferred terms changed."
        ),
    )
    VALUE_COUNT_CACHE_REFRESH: int = Field(
        default=300,
        description=(
            "Frequency (in seconds) to check whether a document has been synced to "
            "the search index since the value counts were last counted."
        ),
    )


class AdminConfiguration(_SecretSettings):
    """Admin API configuration."""

    ADMIN_KEY: SecretStr | None = Field(
        default=None,
        description=(
            "Secret key required to use admin endpoints. "
            "Admin endpoints are not mounted when this is unset."
        ),
    )


class FeatureConfiguration(BaseSettings):
    """Feature flags."""

    FEATURE_AI: bool = Field(
        default=False,
        description="Enable the POST /ai/* endpoints. Disabled by default. They send "
        "users' queries to the LLM. For sensitive data, use a self-hosted LLM.",
    )


class AIConfiguration(_SecretSettings):
    """AI/LLM configuration."""

    LLM_PROVIDER: str = Field(
        default="openai",
        description="LLM provider, as pydantic-ai names it. 'openai' is any "
        "OpenAI-compatible server, such as Ollama. Other providers, such as "
        "'anthropic' or 'google-gla', read their credentials from their own "
        "environment variables.",
    )
    LLM_MODEL: str = Field(description="LLM model name, as the provider names it.")
    LLM_BASE_URL: str | None = Field(
        default=None, description="LLM API base URL, for the 'openai' provider."
    )
    LLM_API_KEY: SecretStr | None = Field(
        default=None, description="LLM API key, for the 'openai' provider."
    )
    LLM_MAX_TOKENS: int = Field(
        default=1024,
        gt=0,
        description="The most tokens the model may generate in one reply.",
    )
    LLM_TIMEOUT: float = Field(
        default=60,
        gt=0,
        description="Maximum amount of seconds the model may take to answer one query, all "
        "tool calls and corrections included.",
    )
    LLM_REQUESTS_PER_MINUTE: int = Field(
        default=10,
        gt=0,
        description="The number of queries each user may send to /ai/filters in a minute. "
        "Counted per server replica.",
    )

    @model_validator(mode="after")
    def validate_openai_settings(self) -> AIConfiguration:
        if self.LLM_PROVIDER == "openai" and not (
            self.LLM_BASE_URL and self.LLM_API_KEY
        ):
            raise ValueError(
                "LLM_BASE_URL and LLM_API_KEY are required for the 'openai' provider."
            )
        return self


class OIDCConfiguration(_SecretSettings):
    """OIDC relying party configuration."""

    BASE_URL: str = Field(description="Public base URL this API is served at.")
    OIDC_URL: str = Field(description=("OIDC issuer URL."))
    OIDC_CLIENT_ID: str = Field(
        description="OIDC client ID registered with the issuer."
    )
    OIDC_CLIENT_SECRET: SecretStr = Field(
        description="OIDC client secret registered with the issuer."
    )
    OIDC_REDIRECT_URL: str | None = Field(
        default=None,
        description=(
            "OIDC redirect URL to send the user to after login/logout. Defaults to "
            "/docs endpoint when unset."
        ),
    )
    OIDC_SCOPE: str = Field(
        default="openid profile email offline_access",
        description=(
            "OIDC scopes to request. LS AAI issues a refresh token only when "
            "`offline_access` is requested and allowed for the client."
        ),
    )
    OIDC_SECURE_COOKIE: bool = Field(
        default=True,
        description=(
            "Set the Secure attribute on session/login cookies. Disable only for "
            "plain-HTTP deployments (e.g. local development without TLS)."
        ),
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def callback_url(self) -> str:
        """OIDC callback URL registered with the issuer."""
        return urljoin(self.BASE_URL, "/callback")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def redirect_url(self) -> str:
        """URL to send the user to after login/logout."""
        return self.OIDC_REDIRECT_URL or urljoin(self.BASE_URL, "/docs")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def post_logout_redirect_url(self) -> str:
        """URL to send the user to after logout: redirect_url's origin, path dropped."""
        parsed = urlparse(self.redirect_url)
        return f"{parsed.scheme}://{parsed.netloc}/"


class SdSubmitSyncConfiguration(_SecretSettings):
    """Configuration for syncing published submissions from the SD Submit API."""

    SD_SUBMIT_API_URL: str = Field(description="SD Submit API base URL.")
    SD_SUBMIT_PRIVATE_KEY: SecretStr = Field(
        description=(
            "Base64-encoded PEM EC private key to sign the SD Submit API JWT token. "
            "The submit API has the public key to verify the JWT token."
        )
    )
    SD_SUBMIT_AUDIENCE: str = Field(
        description=(
            "Audience of the SD Submit API JWT tokens. Must be the audience "
            "the API expects, or the JWT token is rejected."
        )
    )
    SD_SUBMIT_ISSUER: str = Field(
        default="sd-search-api",
        description="Issuer of the SD Submit API tokens, naming this service.",
    )

    @field_validator("SD_SUBMIT_PRIVATE_KEY")
    @classmethod
    def decode_private_key(cls, value: SecretStr) -> SecretStr:
        """Decode and parse the base64-encoded PEM private key."""
        try:
            key = base64.b64decode(value.get_secret_value(), validate=True)
        except Exception as ex:
            raise ValueError(
                "SD_SUBMIT_PRIVATE_KEY must be a valid base64-encoded string"
            ) from ex
        # Parse the key here to report errors when the configuration is loaded.
        try:
            load_pem_private_key(key, password=None)
        except Exception as ex:
            raise ValueError(
                "SD_SUBMIT_PRIVATE_KEY must decode to an unencrypted PEM private key"
            ) from ex
        return SecretStr(key.decode("utf-8"))


class Crypt4GHConfiguration(_SecretSettings):
    """Configuration for decrypting Crypt4GH encrypted source material."""

    C4GH_KEY_FILE: str | None = Field(
        default=None,
        description=(
            "Path to a Crypt4GH private key file (.sec) for decrypting .c4gh files. "
            "Unset when the source material is not encrypted."
        ),
    )
    C4GH_PASSPHRASE: SecretStr | None = Field(
        default=None,
        description="Passphrase of the Crypt4GH private key, unset for an unprotected key.",
    )


def secret_value(secret: SecretStr | None) -> str | None:
    """Return the value of an optional secret, or None if it is unset."""
    return secret.get_secret_value() if secret is not None else None


def deployment_config() -> DeploymentConfiguration:
    """Get deployment configuration."""
    return DeploymentConfiguration()


def database_config() -> DatabaseConfiguration:
    """Get database configuration for the user who uses, but does not own, the tables."""
    return DatabaseConfiguration()


def database_admin_config() -> DatabaseAdminConfiguration:
    """Get database configuration for the user who owns, but does not use, the tables."""
    return DatabaseAdminConfiguration()


def opensearch_config() -> OpenSearchConfiguration:
    """Get OpenSearch configuration."""
    return OpenSearchConfiguration()


def opensearch_admin_config() -> OpenSearchAdminConfiguration:
    """Get OpenSearch configuration for the admin user."""
    return OpenSearchAdminConfiguration()


def snowstorm_config() -> SnowstormConfiguration:
    """Get Snowstorm configuration."""
    return SnowstormConfiguration()


def admin_config() -> AdminConfiguration:
    """Get admin configuration."""
    return AdminConfiguration()


def cache_config() -> CacheConfiguration:
    """Get in-memory cache configuration."""
    return CacheConfiguration()


def feature_config() -> FeatureConfiguration:
    """Get feature flag configuration."""
    return FeatureConfiguration()


def ai_config() -> AIConfiguration:
    """Get AI configuration."""
    return AIConfiguration()


def oidc_config() -> OIDCConfiguration:
    """Get OIDC configuration."""
    return OIDCConfiguration()


def sd_submit_sync_config() -> SdSubmitSyncConfiguration:
    """Get the SD Submit API sync configuration."""
    return SdSubmitSyncConfiguration()


def crypt4gh_config() -> Crypt4GHConfiguration:
    """Get the Crypt4GH decryption configuration."""
    return Crypt4GHConfiguration()
