"""运行时、模型适配器和工具共用的数据类型及接口。"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel


@dataclass(frozen=True)
class ToolCall:
    """模型请求的一次工具调用。`id` 用来关联后续结果。"""

    id: str
    name: str
    arguments: str  # 保留原始 JSON，参数格式有误时也能按调用 ID 回报错误。


@dataclass(frozen=True)
class Message:
    """系统指令、用户输入或助手回复。助手的一轮回复可以包含多个工具调用。"""

    role: Literal["system", "user", "assistant"]
    text: str = ""
    calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True)
class ToolResult:
    """回传给模型的工具结果，包含原调用 ID、结果内容和成败状态。"""

    tool_call_id: str
    content: str
    success: bool


def decode_message(item: dict) -> Message | ToolResult:
    """从检查点或会话记录还原消息及其关联的工具调用。"""
    if "role" in item:
        return Message(**{**item, "calls": tuple(ToolCall(**call) for call in item["calls"])})
    return ToolResult(**item)


class Tool(Protocol):
    """工具的名称、参数模型与执行入口，参数模型同时用于校验和生成 JSON Schema。"""

    name: str
    description: str
    parameters: type[BaseModel]

    def execute(self, arguments: BaseModel) -> str:
        """接收已校验的参数并返回文本结果。"""
        ...


class ToolRejected(ValueError):
    """操作确定未执行，可直接向模型说明原因。"""


class ToolFailed(Exception):
    """工具已结束且明确返回失败，保留其输出供模型判断。"""


@runtime_checkable
class VersionedTool(Protocol):
    """需要按预览版本执行的工具。"""

    def preview(self, arguments: BaseModel) -> dict[str, str]: ...
    def execute(self, arguments: BaseModel, *, version: str | None) -> str: ...


@dataclass(frozen=True)
class ModelResponse:
    """模型回复和供应商报告的总 Token 用量。缺少用量时为 None。"""

    message: Message
    total_tokens: int | None = None
    completion_tokens: int | None = None


class Model(Protocol):
    """模型适配器遵守的协议，供运行时发起一次模型请求。"""

    def respond(
        self,
        messages: Sequence[Message | ToolResult],
        tools: Sequence[Tool],
        *,
        max_output_tokens: int,
        timeout: float,
    ) -> ModelResponse:
        """在指定输出 Token 上限和超时（秒）内请求模型，返回回复与可用的总用量。"""
        ...
