"""生成执行事件的公开字段，用摘要关联同一次工具调用。"""

import hashlib

from harness.runtime.state import State


def event_details(state: State, status: str, event: str) -> dict:
    """从执行后的状态提取事件字段，工具参数和结果留在检查点中。"""
    details = {"status": status, "phase": state.phase, "step": state.steps}
    if event == "compaction_started":
        details.update(covered=state.compact_until, reserved_tokens=state.reservation)
    elif event == "compaction_completed":
        details.update(covered=state.summary.covered, compactions=state.compactions)
    call_id = None
    # 已处理的调用已经移出待办列表，其 ID 从刚写入的工具结果取得。
    if event in {"tool_completed", "tool_rejected", "denied", "manual_result"}:
        call_id = state.messages[-1].tool_call_id
    elif state.pending:
        call_id = state.pending[0].id
        if event == "tool_started":
            details["tool"] = state.pending[0].name
    if call_id:
        # 事件订阅用摘要关联同一次调用，详细参数留在任务快照中。
        details["call_ref"] = hashlib.sha256(call_id.encode()).hexdigest()[:16]
    return details
