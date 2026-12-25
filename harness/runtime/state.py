"""单次任务的内存状态，以及供 SQLite 保存的检查点格式。"""

import json
import time
import uuid
from dataclasses import asdict, dataclass, field

from harness.context.compaction import Summary
from harness.context.config import ContextConfig, DEFAULT_TASK_TOKENS
from harness.context.messages import record_tool_result, start_messages
from harness.core.protocols import Message, ToolCall, ToolResult, decode_message
from harness.security.approval import approval_binding


@dataclass
class State:
    """保存消息、预算和下一步所需的信息。

    `phase` 表示执行循环内部的位置。`pending` 按模型给出的顺序保存待执行调用。
    """

    messages: list[Message | ToolResult]
    deadline: float
    max_steps: int = 8
    max_tokens: int = DEFAULT_TASK_TOKENS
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
    context: ContextConfig = field(default_factory=ContextConfig)
    summary: Summary | None = None
    compact_until: int = 0
    compactions: int = 0
    request_start: int = 0  # 本次请求选中的历史起点，旧检查点默认发送完整历史。
    edit_preview: dict[str, str] | None = None  # 当前待审批的路径、文件版本和实际差异。

    @classmethod
    def start(cls, prompt, history=(), *, system_prompt=None, max_steps=8, timeout=120,
              max_tokens=DEFAULT_TASK_TOKENS, context: ContextConfig | None = None, summary: Summary | None = None):
        """复制已有历史、加入当前用户消息，并计算本次任务的截止时间。"""
        if min(max_steps, timeout, max_tokens) <= 0:
            raise ValueError("执行预算必须大于零。")
        messages, history_size = start_messages(prompt, history, system_prompt)
        if summary and not summary.matches(messages):
            summary = None
        return cls(messages, time.time() + timeout, max_steps, max_tokens, history_size=history_size,
                   context=context or ContextConfig.from_env(), summary=summary)

    def binding(self) -> str:
        """取得当前待执行调用的审批凭证。"""
        return approval_binding(self)

    def finish_call(self, result):
        """写入队首调用的结果，清除该调用的审批，再选择下一执行阶段。"""
        record_tool_result(self.messages, self.pending[0], result)
        self.pending.pop(0)
        self.approved = ""
        self.edit_preview = None
        self.invocation_replay_safe = None
        self.phase = "tool" if self.pending else "model"

    def dump(self):
        """将当前状态编码为检查点 JSON。"""
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def load(cls, raw):
        """从检查点还原普通消息、工具结果和待执行调用。"""
        data = json.loads(raw)
        data["messages"] = [decode_message(item) for item in data["messages"]]
        data["pending"] = [ToolCall(**call) for call in data["pending"]]
        data["context"] = ContextConfig(**data.get("context", {}))
        if data.get("summary"):
            data["summary"] = Summary(**data["summary"])
        return cls(**data)
