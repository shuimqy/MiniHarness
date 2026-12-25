"""Python 库入口，用于在当前进程内运行一轮对话。"""

from collections.abc import Callable, Sequence

from pydantic import BaseModel

from harness.context.config import ContextConfig, DEFAULT_TASK_TOKENS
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
    system_prompt: str | None = None,
    on_tool_start: Callable[[str, BaseModel], None] | None = None,
    timeout: float = 120,
    max_tokens: int = DEFAULT_TASK_TOKENS,
    context: ContextConfig | None = None,
    cancelled: Callable[[], bool] | None = None,
    approve: Callable[[ToolCall], bool] | None = None,
    approve_edit: Callable[[ToolCall, dict[str, str]], bool] | None = None,
) -> str:
    """推进状态机至最终回复，并在成功时更新传入的聊天历史。

    取消回调在推进前检查。编辑审批回调同时收到目标版本和差异。
    """
    registry = tools if isinstance(tools, ToolRegistry) else ToolRegistry(tools)
    state = State.start(
        prompt,
        history or (),
        system_prompt=system_prompt,
        max_steps=max_steps,
        timeout=timeout,
        max_tokens=max_tokens,
        context=context,
    )
    while state.phase != "completed":
        if cancelled and cancelled():
            raise ValueError("任务已取消。")
        if state.phase == "approval":
            call = state.pending[0]
            if state.edit_preview is not None:
                allow = approve_edit and approve_edit(call, dict(state.edit_preview))
            else:
                allow = approve and approve(call)
            if allow:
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
