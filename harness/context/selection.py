"""为单次模型请求选择消息，并估算消息与工具定义的输入预算。"""

import json
from collections.abc import Sequence
from dataclasses import asdict

from harness.context.messages import Entry, assistant_call_ids, system_prefix
from harness.core.protocols import Message, Tool, ToolResult


def encoded_size(item: Entry) -> int:
    """用 JSON 的 UTF-8 字节数保守估算消息大小。"""
    return len(json.dumps(asdict(item), ensure_ascii=False).encode())


def select_history(messages: Sequence[Entry], history_size: int, tools: Sequence[Tool], input_limit: int) -> tuple[int, int]:
    """保留系统前缀和本轮全部消息，按完整用户轮次向前选取最近历史。

    返回历史起点和估算大小。必要内容超限时由运行时处理预算耗尽。
    """
    prefix = system_prefix(messages)
    schemas = [(tool.name, tool.description, tool.parameters.model_json_schema()) for tool in tools]
    # 与完整 JSON 数组的估算一致：基础包装、64 字节余量，以及消息间的逗号和空格。
    size = len(json.dumps([[], schemas], ensure_ascii=False).encode()) + 64
    required = [*messages[:prefix], *messages[history_size:]]
    size += sum(encoded_size(item) + 2 for item in required) - 2
    start = history_size
    turn_size = 0
    for index in range(history_size - 1, prefix - 1, -1):
        item = messages[index]
        turn_size += encoded_size(item) + 2
        if size + turn_size > input_limit:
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
