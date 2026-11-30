"""Worker 和 Python 库入口共用的任务执行状态机。

每次调用 advance() 推进一个可独立保存的步骤。
"""

import json
import time
from dataclasses import asdict

from harness.core.protocols import Model, ToolResult
from harness.runtime.errors import BudgetExceeded, StepLimitExceeded
from harness.runtime.state import State


def remaining_time(state: State) -> float:
    """计算剩余秒数，已到截止时间时终止推进。"""
    seconds = state.deadline - time.time()
    if seconds <= 0:
        raise BudgetExceeded("任务已超时。")
    return seconds


def advance(state: State, model: Model, registry, on_start=None):
    """原地更新状态，返回本步事件类型，由调用方决定何时持久化。

    模型预算预留和实际请求分两步，工具调用登记和实际执行也分两步。
    Worker 可在发出请求或调用前保存检查点，供重启时判断如何恢复。
    """
    timeout = remaining_time(state)
    if state.phase == "model":
        if state.steps >= state.max_steps:
            raise StepLimitExceeded(f"本轮已调用模型 {state.steps} 次，仍未得到最终答复。")
        schemas = [(t.name, t.description, t.parameters.model_json_schema()) for t in registry.tools]
        payload = json.dumps([[asdict(m) for m in state.messages], schemas], ensure_ascii=False)
        # 以 UTF-8 字节数保守预留输入，再按供应商返回的实际用量结算。
        estimate = len(payload.encode()) + 64
        state.output_limit = min(4096, state.max_tokens - state.tokens - estimate)
        if state.output_limit < 1:
            raise BudgetExceeded("Token 预算已耗尽。")
        state.reservation = estimate + state.output_limit
        state.tokens += state.reservation
        state.steps += 1
        state.phase = "request"
        return "model_started"

    if state.phase == "request":
        response = model.respond(
            tuple(state.messages),
            registry.tools,
            max_output_tokens=state.output_limit,
            timeout=timeout,
        )
        reply = response.message
        usage = response.total_tokens
        # 已在请求前预留预算，结算时只补记实际用量与预留的差额。
        if usage is None:
            charged = state.reservation - state.output_limit + len(json.dumps(asdict(reply), ensure_ascii=False).encode())
        else:
            charged = usage
            state.actual_tokens += usage
        state.tokens += charged - state.reservation
        state.reservation = 0
        remaining_time(state)
        if state.tokens > state.max_tokens:
            raise BudgetExceeded("Token 预算已耗尽。")
        if reply.role != "assistant" or not (reply.calls or reply.text.strip()):
            raise ValueError("模型回复为空或角色无效。")
        ids = [call.id for call in reply.calls]
        if not all(ids) or len(set(ids)) != len(ids):
            raise ValueError("工具调用必须具有非空且唯一的 ID。")
        state.messages.append(reply)
        state.pending = list(reply.calls)
        if state.pending:
            state.phase = "tool"
            return "model_replied"
        state.answer = reply.text
        state.phase = "completed"
        return "completed"

    call = state.pending[0]
    if state.tokens >= state.max_tokens:
        raise BudgetExceeded("Token 预算已耗尽。")
    if state.phase == "tool":
        validation = registry.validate(call)
        if isinstance(validation, ToolResult):
            state.finish_call(validation)
            return "tool_rejected"
        if registry.requires_approval(call) and state.approved != state.binding():
            state.phase = "approval"
            return "approval_requested"
        state.invocation_replay_safe = registry.replay_safe(call)
        # 先标记即将执行并返回，下一步才调用工具。
        state.phase = "invoking"
        return "tool_started"
    if state.phase == "invoking":
        if registry.requires_approval(call) and state.approved != state.binding():
            state.phase = "approval"
            return "approval_requested"
        result = registry.execute(call, on_start)
        state.finish_call(result)
        return "tool_completed" if result.success else "tool_rejected"
    raise ValueError("未知的运行阶段。")
