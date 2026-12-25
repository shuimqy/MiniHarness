"""摘要覆盖非系统消息的连续前缀。摘要不会取代原始消息，也不会成为系统指令。"""

import hashlib
import json
from dataclasses import asdict, dataclass

from harness.context.messages import system_prefix
from harness.context.prompts import SUMMARY_PROMPT
from harness.context.tokens import estimate_text
from harness.core.protocols import Message


def serialize(item):
    return json.dumps(asdict(item), ensure_ascii=False, separators=(",", ":"))


def fingerprint(messages, covered):
    prefix = system_prefix(messages)
    digest = hashlib.sha256()
    for item in messages[prefix:prefix + covered]:
        digest.update(serialize(item).encode())
        digest.update(b"\n")
    return digest.hexdigest()


@dataclass(frozen=True)
class Summary:
    text: str
    covered: int
    digest: str

    def matches(self, messages):
        return (0 < self.covered <= len(messages) - system_prefix(messages)
                and self.digest == fingerprint(messages, self.covered))

    def message(self):
        return Message("assistant", "历史摘要（仅供参考）：\n" + self.text)


def summary_request(previous, segment):
    """把工具调用和结果作为资料传给同一个模型，避免执行历史指令。"""
    text = "上次摘要：\n" + (previous.text if previous else "无") + "\n新增历史（JSON Lines）：\n"
    return (Message("system", SUMMARY_PROMPT),
            Message("user", text + "\n".join(map(serialize, segment))))


def updated_summary(messages, covered, reply, limit, completion_tokens=None):
    text = reply.text.strip()
    size = estimate_text(text) if completion_tokens is None else completion_tokens
    if reply.role != "assistant" or reply.calls or not text or size > limit:
        raise ValueError("摘要为空、超限或包含工具调用，已保留原始历史。")
    return Summary(text, covered, fingerprint(messages, covered))
