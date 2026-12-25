"""根据执行检查点决定中断、续跑和进程重启后的处理方式。"""

import time
import uuid
from collections.abc import Callable

from harness.context.compaction import Summary
from harness.context.messages import resume_messages
from harness.core.protocols import Message, ToolCall, ToolResult
from harness.runtime.state import State


def freeze_checkpoint(state: State, requested_at: float) -> None:
    """冻结剩余时间，标记下次应从哪个可重试的阶段重新进入。"""
    state.interrupted_time_remaining = max(0.0, state.deadline - requested_at)
    if state.phase == "request":
        # 发出的请求可能已经产生费用，保留预算预留并重新调度模型。
        state.phase = "model"
    elif state.phase in {"approval", "invoking"}:
        if state.phase == "approval":
            state.approval_nonce = uuid.uuid4().hex
        state.phase = "tool"


def restore_checkpoint(state: State, history: list[Message | ToolResult], summary: Summary | None = None) -> None:
    """更新会话历史并恢复倒计时，保留当前任务自己的消息和工具结果。"""
    remaining = state.interrupted_time_remaining
    if remaining is None:
        raise ValueError("任务缺少中断检查点。")
    state.messages, state.history_size = resume_messages(state.messages, state.history_size, history)
    # 恢复前可能插入了新轮次。只复用与当前原文前缀一致的摘要。
    candidates = [s for s in (state.summary, summary) if s and s.matches(state.messages)]
    state.summary = max(candidates, key=lambda s: s.covered, default=None)
    state.compact_until = 0
    state.deadline = time.time() + remaining
    state.interrupted_time_remaining = None


def can_continue(state: State) -> bool:
    """检查中断快照是否还有时间、模型步数和 Token 预算。"""
    remaining = state.interrupted_time_remaining
    return remaining is not None and remaining > 0 and state.steps < state.max_steps and state.tokens < state.max_tokens


def has_unconfirmed_effect(state: State) -> bool:
    """无法安全重试的工具已开始执行，需要等待结果或人工核对。"""
    return state.phase == "invoking" and state.invocation_replay_safe is not True


def recover_after_restart(state: State, can_replay: Callable[[ToolCall], bool], *, cancel_requested: bool) -> str:
    """调整遗留检查点并返回任务状态，调用方在事务内保存决定。"""
    status = "queued"
    if state.phase == "invoking":
        if state.invocation_replay_safe is True and can_replay(state.pending[0]):
            state.phase = "tool"
        else:
            status = state.phase = "uncertain"
    elif state.phase == "request":
        # 上次请求可能已发出，重新调度时保留其预算预留。
        state.phase = "model"
    if cancel_requested and status != "uncertain":
        status = "cancelled"
    return status
