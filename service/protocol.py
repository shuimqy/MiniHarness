"""App Server ????????????????"""

from harness.context.config import DEFAULT_TASK_TOKENS
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RequestParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartTurn(RequestParams):
    # 未指定时沿用普通会话，空字符串表示画布上的独立根节点。
    parent_run_id: str | None = Field(default=None, max_length=128)
    prompt: str = Field(min_length=1, max_length=12000)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=128)
    max_steps: int = Field(default=8, ge=1)
    max_tokens: int = Field(default=DEFAULT_TASK_TOKENS, ge=1)
    timeout: int = Field(default=120, ge=1)


class SessionList(RequestParams):
    offset: int = Field(default=0, ge=0, le=(1 << 63) - 1)


class SessionRef(RequestParams):
    session_id: str = Field(min_length=1, max_length=128)


class SetPermissions(SessionRef):
    mode: Literal["read-only", "ask", "auto"]


class TurnPage(SessionRef):
    before: int | None = Field(default=None, ge=1, le=(1 << 63) - 1)


class Directory(RequestParams):
    path: str = Field(default=".", min_length=1, max_length=4096)


class RunRef(RequestParams):
    run_id: str = Field(min_length=1, max_length=128)


class EventQuery(RunRef):
    after: int = Field(default=0, ge=0, le=(1 << 63) - 1)


class Decision(RunRef):
    binding: str = Field(min_length=64, max_length=64)
    allow: bool


class Resolution(RunRef):
    binding: str = Field(min_length=64, max_length=64)
    result: str = Field(max_length=12000)
    success: bool


class RequestError(Exception):
    """公开接口的可预期失败，code 可由接入层映射为响应状态。"""

    def __init__(self, code: str, message: str, fields: list | None = None):
        super().__init__(message)
        self.code = code
        self.fields = fields

    def payload(self) -> dict:
        result = {"code": self.code, "message": str(self)}
        if self.fields is not None:
            result["fields"] = self.fields
        return result
