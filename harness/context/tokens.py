"""发送前在本地估算 Token，结算优先使用模型返回的实际用量。"""

import json
import re
from dataclasses import asdict

from harness.core.protocols import ToolResult


def estimate_text(text: str) -> int:
    """粗估中英文和代码。字母数字每三字符一个，标点、汉字单计，其他 Unicode 按字节折算。"""
    total = 0
    for part in re.findall(r"[A-Za-z0-9_]+| +|.", text, re.DOTALL):
        if part.isascii():
            total += (len(part) + 2) // 3
        else:
            total += 1 if "\u4e00" <= part <= "\u9fff" else (len(part.encode()) + 1) // 2
    return total


def estimate_entry(item):
    if isinstance(item, ToolResult):
        return 16 + estimate_text(item.tool_call_id) + estimate_text(item.content)
    return 6 + estimate_text(item.text) + sum(
        16 + estimate_text(json.dumps(asdict(call), ensure_ascii=False)) for call in item.calls
    )


def estimate_input(messages, tools=()):
    schemas = [(tool.name, tool.description, tool.parameters.model_json_schema()) for tool in tools]
    overhead = 16 + (estimate_text(json.dumps(schemas, ensure_ascii=False)) + 16 * len(tools) if schemas else 0)
    return overhead + sum(map(estimate_entry, messages))
