"""划分完整消息组并校验配对。字节统计仅供早期实验使用。"""

import json
from collections.abc import Sequence
from dataclasses import asdict

from harness.context.messages import Entry, assistant_call_ids, system_prefix
from harness.core.protocols import Message, ToolResult


def encoded_size(item: Entry) -> int:
    """用 JSON 的 UTF-8 字节数保守估算消息大小。"""
    return len(json.dumps(asdict(item), ensure_ascii=False).encode())


def groups(messages: Sequence[Entry], start: int):
    """调用及其所有结果是一个不可拆的单元，调用方先校验消息序列。"""
    index = start
    while index < len(messages):
        item = messages[index]
        if not isinstance(item, Message):
            raise ValueError("摘要边界不能落在工具调用组内。")
        end = index + 1 + len(item.calls)
        yield index, end
        index = end


def recent_turns(messages: Sequence[Entry], history_size: int, budget: int) -> tuple[int, int]:
    """按历史字节预算选取完整轮次，返回起始下标及保留量，排除系统前缀。"""
    prefix = system_prefix(messages)
    size = 0
    start = history_size
    turn_size = 0
    for index in range(history_size - 1, prefix - 1, -1):
        item = messages[index]
        turn_size += encoded_size(item) + 2
        if size + turn_size > budget:
            break
        if index == prefix or isinstance(item, Message) and item.role == "user":
            size += turn_size
            start = index
            turn_size = 0
    return start, size


def request_messages(messages: Sequence[Entry], start: int) -> tuple[Entry, ...]:
    """还原预留预算对应的消息窗口，校验工具调用与结果的配对。"""
    prefix = system_prefix(messages)
    selected = (*messages[:prefix], *messages[max(start, prefix):])
    pending: set[str] = set()
    for index, item in enumerate(selected):
        if isinstance(item, ToolResult):
            if item.tool_call_id not in pending:
                raise ValueError("工具结果缺少对应的调用或重复返回。")
            pending.remove(item.tool_call_id)
        else:
            if pending:
                raise ValueError("助手请求的工具结果尚未齐全。")
            if item.role == "system" and index >= prefix:
                raise ValueError("系统指令必须位于对话开头。")
            if item.calls:
                pending = assistant_call_ids(item)
    if pending:
        raise ValueError("助手请求的工具结果尚未齐全。")
    return selected
