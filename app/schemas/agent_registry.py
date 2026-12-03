"""Version 1 is a deliberately small, secret-free configuration projection."""
import hashlib
import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    max_agent_steps: int = Field(ge=1, le=50)
    turn_timeout_seconds: float = Field(ge=0, le=600)
    max_task_tool_calls: int = Field(ge=1, le=50)
    max_identical_tool_calls: int = Field(ge=1, le=5)
    task_context_tokens: int = Field(ge=200, le=4000)
    recall_top_k: int = Field(ge=1, le=200)
    rerank_top_k: int = Field(ge=1, le=200)
    rerank_min_score: float = Field(ge=0, le=1)
    subquery_split: bool
    evidence_confidence_threshold: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def consistent_retrieval(self):
        if self.rerank_top_k > self.recall_top_k:
            raise ValueError("rerank_top_k must not exceed recall_top_k")
        return self

    def digest(self) -> str:
        payload = {"schema_version": 1, "config": self.model_dump()}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class CreateRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: AgentConfig
    base_revision_id: UUID | None = None
    request_id: UUID


def config_diff(left: AgentConfig, right: AgentConfig) -> list[dict]:
    a, b = left.model_dump(), right.model_dump()
    return [{"field": key, "before": a[key], "after": b[key]}
            for key in sorted(a) if a[key] != b[key]]
