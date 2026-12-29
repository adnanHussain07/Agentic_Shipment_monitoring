"""Environment-driven settings, so no module reads os.environ on its own."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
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
    # note: haiku everywhere keeps live runs cheap, see the model policy in PROGRESS.md
    model_fast: str = "claude-haiku-5-5"
    model_strong: str = "claude-haiku-5-5"
    model_judge: str = "claude-haiku-5-5"

    llm_provider: Literal["anthropic", "openrouter"] = "anthropic"
    openrouter_api_key: SecretStr | None = None
    openrouter_model_fast: str = "z-ai/glm-5.3:free"
    openrouter_model_strong: str = "z-ai/glm-5.3:free"

    sdk_auth: Literal["subscription", "api_key"] = "subscription"
    sdk_model: str = "claude-haiku-5-5"

    database_url: SecretStr = SecretStr("postgresql://agent:agent@127.0.0.1:5432/agentdb")
    checkpointer_backend: Literal["postgres", "sqlite", "memory"] = "postgres"
    sqlite_path: Path = Path("data/shipdesk.sqlite")
    # note: per process. each run also holds one postgres connection for its lock
    max_parallel_runs: int = Field(default=8, ge=1)
    # note: over any of these, the run goes to a person (decision 55)
    max_tool_calls: int = Field(default=12, ge=1)
    max_tries_per_call: int = Field(default=2, ge=1)
    max_runs_per_shipment_per_hour: int = Field(default=5, ge=1)

    mcp_transport: Literal["stdio", "http"] = "stdio"
    # note: 127.0.0.1, on windows localhost tries ipv6 first and that costs time
    mcp_http_url: str = "http://127.0.0.1:8765/mcp"
    mcp_auth_issuer: str = "http://127.0.0.1:8765"
    # note: the signing key and the client secrets are created here, data/ is not in git
    mcp_auth_dir: Path = Path("data/mcp_auth")
    # note: set by our own client for one stdio process and one message, never in .env
    mcp_action_token: SecretStr | None = None

    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_project_id: str | None = None
    langfuse_secret_key: SecretStr | None = None
    # note: off unless asked for. keys in .env alone never send anything
    trace_export: Literal["none", "langfuse", "otlp"] = "none"
    otel_exporter_otlp_endpoint: str | None = None
    trace_jsonl_path: Path = Path("data/traces.jsonl")
    capture_tool_io: Literal["off", "redacted", "full"] = "redacted"

    def model_for(self, tier: Literal["fast", "strong"]) -> str:
        """Pick the model here, so a build can't send a Claude ID to another provider."""
        if self.llm_provider == "openrouter":
            return self.openrouter_model_fast if tier == "fast" else self.openrouter_model_strong
        return self.model_fast if tier == "fast" else self.model_strong

    @field_validator("trace_jsonl_path", "mcp_auth_dir", "sqlite_path")
    @classmethod
    def _anchor_to_repo(cls, path: Path) -> Path:
        # note: an absolute path stays as it is
        return repo_root() / path
