"""Worker 和 Python 库入口共用的任务执行状态机。

每次调用 advance() 推进一个可独立保存的步骤。
"""

import time

from harness.context.messages import assistant_call_ids
from harness.context.compaction import updated_summary
from harness.context.manager import ContextOverflow, compaction_input, model_input, plan_request
from harness.context.tokens import estimate_entry
from harness.core.protocols import Model, ToolResult
from harness.runtime.errors import BudgetExceeded, StepLimitExceeded
from harness.runtime.state import State
from harness.security.approval import ApprovalExpired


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
        remaining = state.max_tokens - state.tokens
        try:
            plan = plan_request(state.messages, state.history_size, registry.tools, state.summary, state.context)
        except ContextOverflow as exc:
            raise BudgetExceeded(str(exc)) from exc
        state.request_start = 0
        state.compact_until = plan.compact_until
        estimate = plan.input_tokens
        state.output_limit = min(plan.output_limit, remaining - estimate)
        if state.compact_until and state.steps + 1 >= state.max_steps:
            raise StepLimitExceeded("剩余模型调用次数不足以完成摘要和后续推理。")
        if state.output_limit < 1:
            raise BudgetExceeded("Token 预算已耗尽。")
        state.reservation = estimate + state.output_limit
        state.tokens += state.reservation
        state.steps += 1
        state.phase = "request"
        return "compaction_started" if state.compact_until else "model_started"

    if state.phase == "request":
        if state.compact_until:
            inputs = compaction_input(state.messages, state.summary, state.compact_until)
        else:
            inputs = model_input(state.messages, state.history_size, state.summary, state.request_start)
        response = model.respond(
            inputs,
            () if state.compact_until else registry.tools,
            max_output_tokens=state.output_limit,
            timeout=timeout,
        )
        reply = response.message
        usage = response.total_tokens
        # 已在请求前预留预算，结算时只补记实际用量与预留的差额。
        if usage is None:
            charged = state.reservation - state.output_limit + estimate_entry(reply)
        else:
            charged = usage
            state.actual_tokens += usage
        state.tokens += charged - state.reservation
        state.reservation = 0
        remaining_time(state)
        if state.tokens > state.max_tokens:
            raise BudgetExceeded("Token 预算已耗尽。")
        if state.compact_until:
            state.summary = updated_summary(
                state.messages, state.compact_until, reply, state.output_limit,
                getattr(response, "completion_tokens", None),
            )
            state.compactions += 1
            state.compact_until = 0
            state.phase = "model"
            return "compaction_completed"
        assistant_call_ids(reply)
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
    plan = registry.prepare(call)
    if isinstance(plan, ToolResult):
        state.finish_call(plan)
        return "tool_rejected"
    # 自动审批也绑定进入 invoking 前的文件版本，不能把预览替换成新版本直接执行。
    if state.phase == "invoking" and not plan.needs_approval and state.edit_preview != plan.preview:
        state.finish_call(ToolResult(call.id, "文件版本已变化，本次自动修改已取消。", False))
        return "tool_rejected"
    state.edit_preview = plan.preview
    if plan.needs_approval and state.approved != state.binding():
        state.approved = ""
        state.phase = "approval"
        return "approval_requested"
    if state.phase == "tool":
        state.invocation_replay_safe = plan.replay_safe
        # 先标记即将执行并返回，下一步才调用工具。
        state.phase = "invoking"
        return "tool_started"
    if state.phase == "invoking":
        version = state.edit_preview["version"] if state.edit_preview else None
        try:
            result = registry.execute(call, on_start, approved=state.approved == state.binding(), version=version)
        except ApprovalExpired:
            if not plan.needs_approval:
                state.finish_call(ToolResult(call.id, "文件版本已变化，本次自动修改已取消。", False))
                return "tool_rejected"
            state.approved = ""
            state.phase = "tool"
            return "file_changed"
        state.finish_call(result)
        return "tool_completed" if result.success else "tool_rejected"
    raise ValueError("未知的运行阶段。")
