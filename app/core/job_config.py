"""AgentOps process settings. Never loads the application's model credentials."""
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class JobSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOPS_", env_file=None, extra="ignore")
    database_url: str = ""  # Explicit opt-in; no fallback to the business database.
    database_target: str = ""  # host:port/schema, independently pinned by deployment.
    knowledge_database_url: str = ""  # Never falls back to the control database.
    knowledge_database_target: str = ""
    broker_url: str = "redis://127.0.0.1:6379/0"
    log_dir: Path = Path("log/agentops")
    heartbeat_seconds: float = Field(default=2, gt=0, le=5)
    stale_seconds: float = Field(default=30, ge=10)
    scan_seconds: float = Field(default=5, gt=0, le=5)
    dispatch_seconds: float = Field(default=30, ge=5)
    controller_lease_seconds: float = Field(default=15, ge=10)
    terminate_seconds: float = Field(default=10, gt=0, le=10)
    max_runtime_seconds: float = Field(default=1800, gt=0)


def get_settings() -> JobSettings:
    return JobSettings()
