"""Environment-driven settings, so no module reads os.environ on its own."""

from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from shipdesk_core.paths import repo_root


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=repo_root() / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    llm_mode: Literal["mock", "live"] = "mock"
    anthropic_api_key: SecretStr | None = None
    model_fast: str = "claude-haiku-5-5"
    model_strong: str = "claude-sonnet-5-5"
    model_judge: str = "claude-sonnet-5-5"

    database_url: SecretStr = SecretStr("postgresql://agent:agent@localhost:5432/agentdb")
    checkpointer_backend: Literal["postgres", "sqlite", "memory"] = "postgres"

    mcp_transport: Literal["stdio", "http"] = "stdio"
    mcp_http_url: str = "http://localhost:8765/mcp"
    mcp_auth_issuer: str = "http://localhost:8765"

    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    otel_exporter_otlp_endpoint: str | None = None
    trace_jsonl_path: Path = Path("data/traces.jsonl")
    capture_tool_io: Literal["off", "redacted", "full"] = "redacted"

    @field_validator("trace_jsonl_path")
    @classmethod
    def _anchor_to_repo(cls, path: Path) -> Path:
        # note: an absolute path stays as it is
        return repo_root() / path
