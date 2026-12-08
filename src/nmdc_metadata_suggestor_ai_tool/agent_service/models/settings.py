"""Settings models for the E2B agent service."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceSettings(BaseSettings):
    """Runtime settings read from environment variables (or .env in local dev)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # E2B connection & sandbox sizing
    e2b_api_key: SecretStr | None = None
    e2b_api_url: str | None = None
    e2b_domain: str | None = None
    e2b_sandbox_url: str | None = None
    e2b_template: str = "nmdc-agent:dev"
    e2b_sandbox_timeout: int = 900
    e2b_max_concurrent_sandboxes: int = 4
    e2b_extra_allowed_hosts: list[str] = []

    # Vertex AI inside the sandbox (provide raw JSON string or path to key file)
    vertex_project_id: str | None = None
    cloud_ml_region: str = "us"
    vertex_credentials_json: SecretStr | None = None
    GOOGLE_APPLICATION_CREDENTIALS: Path | None = None

    # Optional Langfuse tracing inside the sandbox
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str | None = None
    langfuse_tracing_environment: str = "local"


@dataclass(frozen=True)
class ResolvedSecrets:
    """Validated credentials held in memory (redacted from repr/logs)."""

    e2b_api_key: str = field(repr=False)
    vertex_sa_key_bytes: bytes = field(repr=False)
    vertex_project_id: str
    langfuse_secret_key: str | None = field(default=None, repr=False)
