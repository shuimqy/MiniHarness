"""Python 库入口，用于在当前进程内运行一轮对话。"""

from collections.abc import Callable, Sequence

from pydantic import BaseModel

from harness.core.protocols import Message, Model, Tool, ToolCall, ToolResult
from harness.runtime.engine import advance
from harness.runtime.state import State
from harness.tools.registry import ToolRegistry


def run(
    prompt: str,
    model: Model,
    tools: Sequence[Tool] | ToolRegistry = (),
    *,
    max_steps: int = 8,
    history: list[Message | ToolResult] | None = None,
    on_tool_start: Callable[[str, BaseModel], None] | None = None,
    timeout: float = 120,
    max_tokens: int = 32768,
    cancelled: Callable[[], bool] | None = None,
    approve: Callable[[ToolCall], bool] | None = None,
) -> str:
    """推进状态机至最终回复，并在成功时更新传入的聊天历史。

    取消回调在推进前检查。需要审批时，将待执行调用交给审批回调。
    """
    registry = tools if isinstance(tools, ToolRegistry) else ToolRegistry(tools)
    state = State.start(
        prompt,
        history or (),
        max_steps=max_steps,
        timeout=timeout,
        max_tokens=max_tokens,
    )
    while state.phase != "completed":
        if cancelled and cancelled():
            raise ValueError("任务已取消。")
        if state.phase == "approval":
            call = state.pending[0]
            if approve and approve(call):
                state.approved = state.binding()
                state.phase = "tool"
            else:
                state.finish_call(ToolResult(call.id, "工具调用未获批准。", False))
            continue
        advance(state, model, registry, on_tool_start)
    # 本轮成功后一次性替换历史，避免半截工具调用进入下一轮。
    if history is not None:
        history[:] = state.messages
    return state.answer
