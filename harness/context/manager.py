"""每次模型调用前检查窗口，决定先更新摘要还是直接推理。"""

from dataclasses import dataclass

from harness.context.compaction import Summary, serialize, summary_request
from harness.context.config import ContextConfig
from harness.context.messages import system_prefix
from harness.context.selection import groups, request_messages
from harness.context.tokens import estimate_entry, estimate_input, estimate_text


class ContextOverflow(ValueError):
    """固定内容或单个调用组已大到无法安全容纳。"""


@dataclass(frozen=True)
class Plan:
    input_tokens: int
    output_limit: int
    compact_until: int = 0  # 不含系统前缀，0 表示正常推理。


def model_input(messages, history_size, summary: Summary | None, legacy_start=0):
    """保留当前目标。单轮内较早工具组被压缩后仍原样发送用户要求。"""
    if not summary:
        return request_messages(messages, legacy_start)
    prefix = system_prefix(messages)
    start = prefix + summary.covered
    current = [messages[history_size]] if start > history_size else []
    return request_messages([*messages[:prefix], summary.message(), *current, *messages[start:]], 0)


def compaction_input(messages, summary, until):
    prefix = system_prefix(messages)
    start = prefix + (summary.covered if summary else 0)
    return summary_request(summary, messages[start:prefix + until])


def plan_request(messages, history_size, tools, summary, config: ContextConfig):
    selected = model_input(messages, history_size, summary)
    estimate = estimate_input(selected, tools)
    available = config.context_window - estimate
    if estimate <= config.threshold:
        return Plan(estimate, min(4096, available))

    prefix = system_prefix(messages)
    start = prefix + (summary.covered if summary else 0)
    units = list(groups(messages, start))
    # 至少保留最后一个完整单元。预算足够时继续向前保留近期原文。
    cut = len(messages)
    kept = 0
    for left, right in reversed(units):
        size = sum(map(estimate_entry, messages[left:right]))
        if kept and kept + size > config.keep_recent_tokens:
            break
        kept += size
        cut = left

    # 摘要请求本身也必须放进模型窗口，超长导入历史按完整调用组分批处理。
    budget = config.context_window - config.max_summary_tokens - estimate_input(summary_request(summary, ()))
    end = start
    for left, right in units:
        if left >= cut:
            break
        cost = sum(estimate_text(serialize(item)) + 1 for item in messages[left:right])
        if cost > budget:
            break
        budget -= cost
        end = right
    if end > start and not (start == history_size and end == history_size + 1):
        until = end - prefix
        size = estimate_input(compaction_input(messages, summary, until))
        return Plan(size, config.max_summary_tokens, until)

    # 只剩系统前缀、当前目标或不可拆分的调用组时，允许使用预留区，禁止无限重试。
    if available > 0:
        return Plan(estimate, min(4096, available))
    raise ContextOverflow("系统前缀、当前目标或单个工具调用组过大，无法放入模型窗口。")
