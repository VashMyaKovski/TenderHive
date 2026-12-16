from typing import Annotated, Literal

from cryptography.fernet import Fernet
from pydantic import (
    AliasChoices,
    Field,
    HttpUrl,
    IPvAnyAddress,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from modelgw.policy.prompts import PROMPTS
from modelgw.schemas import Identifier, Task

_PROVIDER_ENDPOINTS = {
    "nvidia_base_url": ("integrate.api.nvidia.com", "/v1"),
    "openrouter_base_url": ("openrouter.ai", "/api/v1"),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MODEL_GW_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    provider: Literal["openrouter", "nvidia"]
    openrouter_api_key: SecretStr | None = Field(
        default=None, validation_alias="OPENROUTER_API_KEY"
    )
    openrouter_base_url: HttpUrl | None = Field(
        default=None, validation_alias="OPENROUTER_BASE_URL"
    )
    openrouter_chat_model: Identifier | None = Field(
        default=None, validation_alias="OPENROUTER_MODEL_TEST"
    )
    openrouter_embeddings_model: Identifier | None = Field(
        default=None, validation_alias="OPENROUTER_EMBEDDING_MODEL"
    )
    openrouter_vision_model: Identifier | None = Field(
        default=None, validation_alias="OPENROUTER_VISION_MODEL"
    )
    nvidia_api_key: SecretStr | None = Field(default=None, validation_alias="NVIDIA_API_KEY")
    nvidia_base_url: HttpUrl | None = Field(default=None, validation_alias="NVIDIA_BASE_URL")
    chat_model: Identifier | None = Field(default=None, validation_alias="MODEL_RISK")
    summary_model: Identifier | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENROUTER_SUMMARY_MODEL", "MODEL_GW_SUMMARY_MODEL"),
    )
    embeddings_model: Identifier | None = Field(default=None, validation_alias="MODEL_EMBEDDING")
    vision_model: Identifier | None = Field(default=None, validation_alias="MODEL_VLM")
    embedding_input_type: Literal["query", "passage"] | None = None
    prompt_version: Identifier = Field(
        validation_alias=AliasChoices("PROMPT_VERSION", "MODEL_GW_PROMPT_VERSION")
    )
    suggestion_prompt_version: Identifier = Field(
        validation_alias=AliasChoices(
            "SUGGESTION_PROMPT_VERSION", "MODEL_GW_SUGGESTION_PROMPT_VERSION"
        )
    )
    summary_prompt_version: Identifier = Field(
        validation_alias=AliasChoices("SUMMARY_PROMPT_VERSION", "MODEL_GW_SUMMARY_PROMPT_VERSION")
    )
    postgres_dsn: SecretStr
    masking_key: SecretStr | None
    db_timeout_seconds: Annotated[int, Field(ge=2, le=60)]
    pii_masking_enabled: bool = Field(validation_alias="PII_MASKING_ENABLED")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        validation_alias="LOG_LEVEL"
    )
    otlp_endpoint: HttpUrl | None
    otlp_timeout_seconds: Annotated[float, Field(gt=0, le=60)]
    confidence_floor: Annotated[float, Field(gt=0, le=1)]
    timeout_seconds: Annotated[float, Field(gt=0, le=120)] = Field(
        validation_alias=AliasChoices("LLM_TIMEOUT_SECONDS", "MODEL_GW_TIMEOUT_SECONDS")
    )
    max_retries: Annotated[int, Field(ge=0, le=2)] = Field(
        validation_alias=AliasChoices("LLM_MAX_RETRIES", "MODEL_GW_MAX_RETRIES")
    )
    retry_delay_seconds: Annotated[float, Field(gt=0, le=15)]
    max_completion_tokens: Annotated[int, Field(ge=64, le=8192)]
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None
    redis_url: RedisDsn
    redis_timeout_seconds: Annotated[float, Field(gt=0, le=10)]
    cache_ttl_seconds: Annotated[int, Field(ge=1, le=86_400)] = Field(
        validation_alias=AliasChoices("CACHE_TTL_SECONDS", "MODEL_GW_CACHE_TTL_SECONDS")
    )
    bind_host: IPvAnyAddress
    port: Annotated[int, Field(ge=1, le=65535)]

    @field_validator("nvidia_api_key", "openrouter_api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        secret = value.get_secret_value()
        if not secret or any(not 33 <= ord(char) <= 126 for char in secret):
            raise ValueError("API key must be a nonempty token")
        return value

    @field_validator("nvidia_base_url", "openrouter_base_url")
    @classmethod
    def validate_provider_url(cls, value: HttpUrl | None, info: ValidationInfo) -> HttpUrl | None:
        if value is None:
            return None
        field = info.field_name
        assert field is not None
        host, path = _PROVIDER_ENDPOINTS[field]
        if (
            value.scheme != "https"
            or value.host != host
            or value.port != 443
            or value.path not in {path, f"{path}/"}
            or value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
        ):
            raise ValueError(f"expected the HTTPS inference API at {host}{path}/")
        return value

    @field_validator("postgres_dsn")
    @classmethod
    def validate_postgres_dsn(cls, value: SecretStr) -> SecretStr:
        try:
            dsn = PostgresDsn(value.get_secret_value())
        except ValueError:
            raise ValueError("expected a PostgreSQL URL") from None
        if dsn.scheme not in {"postgresql", "postgres"} or dsn.path in {None, "/"}:
            raise ValueError("expected a PostgreSQL URL with a database name")
        return value

    @field_validator("masking_key")
    @classmethod
    def validate_masking_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        try:
            Fernet(value.get_secret_value())
        except ValueError:
            raise ValueError("expected a Fernet key") from None
        return value

    @field_validator("pii_masking_enabled")
    @classmethod
    def require_masking(cls, enabled: bool) -> bool:
        if not enabled:
            raise ValueError("masking must be enabled")
        return enabled

    @field_validator(
        "chat_model",
        "embeddings_model",
        "vision_model",
        "nvidia_api_key",
        "nvidia_base_url",
        "openrouter_api_key",
        "openrouter_base_url",
        "openrouter_chat_model",
        "openrouter_embeddings_model",
        "openrouter_vision_model",
        "masking_key",
        "embedding_input_type",
        "reasoning_effort",
        "otlp_endpoint",
        mode="before",
    )
    @classmethod
    def blank_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def require_credentials_for_models(self) -> Settings:
        if any(self.models().values()):
            url, api_key = self.provider_connection()
            if url is None or api_key is None or self.masking_key is None:
                prefix = self.provider.upper()
                raise ValueError(
                    f"{prefix}_BASE_URL, {prefix}_API_KEY and MODEL_GW_MASKING_KEY "
                    "are required to enable a model"
                )
        return self

    @field_validator("prompt_version")
    @classmethod
    def validate_prompt_version(cls, version: str) -> str:
        if version not in PROMPTS:
            raise ValueError("prompt version is unavailable")
        return version

    @field_validator("suggestion_prompt_version")
    @classmethod
    def validate_suggestion_prompt_version(cls, version: str) -> str:
        if version not in PROMPTS or "question_answer" not in PROMPTS[version]:
            raise ValueError("suggestion prompt version is unavailable")
        return version

    @field_validator("summary_prompt_version")
    @classmethod
    def validate_summary_prompt_version(cls, version: str) -> str:
        if version not in PROMPTS or "offer_summary" not in PROMPTS[version]:
            raise ValueError("summary prompt version is unavailable")
        return version

    def models(self) -> dict[Task, str | None]:
        structured: tuple[Task, ...] = (
            "requirement_extraction",
            "legal_review",
            "supply_matching",
            "risk_review",
            "report_narrative",
            "question_answer",
        )
        if self.provider == "openrouter":
            return {
                "risk_assessment": self.openrouter_chat_model,
                "document_draft": self.openrouter_chat_model,
                "embeddings": self.openrouter_embeddings_model,
                "vision": self.openrouter_vision_model,
                **{task: self.openrouter_chat_model for task in structured},
                "offer_summary": self.summary_model or self.openrouter_chat_model,
            }
        return {
            "risk_assessment": self.chat_model,
            "document_draft": self.chat_model,
            "embeddings": self.embeddings_model,
            "vision": self.vision_model,
            **{task: self.chat_model for task in structured},
            "offer_summary": self.summary_model or self.chat_model,
        }

    def provider_connection(self) -> tuple[HttpUrl | None, SecretStr | None]:
        if self.provider == "openrouter":
            return self.openrouter_base_url, self.openrouter_api_key
        return self.nvidia_base_url, self.nvidia_api_key
