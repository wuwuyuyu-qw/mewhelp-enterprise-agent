from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ResolveJob(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    confirmed_executor_stopped: Literal[True]
    note: str = Field(min_length=10, max_length=2000)


RunStatus = Literal["queued", "starting", "running", "stopping", "unknown", "ok", "failed", "stopped"]
