from typing import Literal
from pydantic import BaseModel, ConfigDict
from app.schemas.agent_registry import AgentConfig


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    revision_id: str
    config: AgentConfig
    digest: str
    build: str
    format: Literal["order-v1"] = "order-v1"
