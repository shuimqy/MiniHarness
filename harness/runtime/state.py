"""单次任务的内存状态，以及供 SQLite 保存的检查点格式。"""

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field

from harness.core.protocols import Message, ToolCall, ToolResult


@dataclass
class State:
    """保存消息、预算和下一步所需的信息。

    `phase` 表示执行循环内部的位置。`pending` 按模型给出的顺序保存待执行调用。
    """

    messages: list[Message | ToolResult]
    deadline: float
    max_steps: int = 8
    max_tokens: int = 32768
    steps: int = 0
    tokens: int = 0  # 用于预算判断，包含实际用量与必要的估算或预留。
    actual_tokens: int = 0  # 只累计供应商报告的用量。
    phase: str = "model"
    pending: list[ToolCall] = field(default_factory=list)
    approved: str = ""
    reservation: int = 0
    output_limit: int = 0
    answer: str = ""
    approval_nonce: str = field(default_factory=lambda: uuid.uuid4().hex)
    invocation_replay_safe: bool | None = None
    history_size: int = 0
    interrupted_time_remaining: float | None = None

    @classmethod
    def start(cls, prompt, history=(), *, max_steps=8, timeout=120, max_tokens=32768):
        """复制已有历史、加入当前用户消息，并计算本次任务的截止时间。"""
        if min(max_steps, timeout, max_tokens) <= 0:
            raise ValueError("执行预算必须大于零。")
        messages = list(history)
        history_size = len(messages)
        messages.append(Message("user", prompt))
        return cls(messages, time.time() + timeout, max_steps, max_tokens, history_size=history_size)

    def interrupt(self, requested_at: float) -> None:
        """冻结剩余时间，标记下次应从哪个可重试的阶段重新进入。"""
        self.interrupted_time_remaining = max(0.0, self.deadline - requested_at)
        if self.phase == "request":
            # 发出的请求可能已经产生费用，保留预算预留并重新调度模型。
            self.phase = "model"
        elif self.phase in {"approval", "invoking"}:
            if self.phase == "approval":
                self.approval_nonce = uuid.uuid4().hex
            self.phase = "tool"

    def continue_with(self, history: list[Message | ToolResult]) -> None:
        """更新会话历史并恢复倒计时，保留当前任务自己的消息和工具结果。"""
        remaining = self.interrupted_time_remaining
        if remaining is None:
            raise ValueError("任务缺少中断检查点。")
        self.messages = [*history, *self.messages[self.history_size:]]
        self.history_size = len(history)
        self.deadline = time.time() + remaining
        self.interrupted_time_remaining = None

    @property
    def can_continue(self) -> bool:
        """检查中断快照是否还有时间、模型步数和 Token 预算。"""
        remaining = self.interrupted_time_remaining
        return remaining is not None and remaining > 0 and self.steps < self.max_steps and self.tokens < self.max_tokens

    def binding(self):
        """为队首调用生成审批标识，绑定任务、调用位置和原始参数。"""
        call = self.pending[0]
        encoded = json.dumps([self.approval_nonce, self.steps, len(self.messages), asdict(call)], sort_keys=True)
        return hashlib.sha256(encoded.encode()).hexdigest()

    def finish_call(self, result):
        """写入队首调用的结果，清除该调用的审批，再选择下一执行阶段。"""
        self.messages.append(result)
        self.pending.pop(0)
        self.approved = ""
        self.invocation_replay_safe = None
        self.phase = "tool" if self.pending else "model"

    def dump(self):
        """将当前状态编码为检查点 JSON。"""
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def load(cls, raw):
        """从检查点还原普通消息、工具结果和待执行调用。"""
        data = json.loads(raw)
        messages = []
        for item in data["messages"]:
            if "role" in item:
                item["calls"] = tuple(ToolCall(**call) for call in item["calls"])
                messages.append(Message(**item))
            else:
                messages.append(ToolResult(**item))
        data["messages"] = messages
        data["pending"] = [ToolCall(**call) for call in data["pending"]]
        return cls(**data)
