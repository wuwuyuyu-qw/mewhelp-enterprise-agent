"""Versioned Enterprise HTTP input; identity fields are server-owned."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import settings
from app.core import memory


class EnterpriseCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class EnterpriseChat(EnterpriseCommand):
    message: str = Field(min_length=1)
    conversation_id: int | None = Field(default=None, gt=0, strict=True)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value):
        if not value.strip() or memory.count_tokens([("human", value)]) > settings.max_user_input_tokens:
            raise ValueError("消息为空或超过单轮输入限制")
        return value


class ResumeCommand(EnterpriseCommand):
    run_id: UUID
    conversation_id: int = Field(gt=0, strict=True)
    interrupt_id: str = Field(min_length=1, max_length=128)


class SelectOrder(ResumeCommand):
    kind: Literal["select_order"]
    order_id: str = Field(min_length=1, max_length=64)


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["approve", "reject"]


class ToolApproval(ResumeCommand):
    kind: Literal["tool_approval"]
    decisions: list[ApprovalDecision] = Field(min_length=1, max_length=1)


EnterpriseResume = Annotated[SelectOrder | ToolApproval, Field(discriminator="kind")]
