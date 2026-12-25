"""组装完整对话记录，保留系统指令和当前任务的消息边界。"""

from collections.abc import Sequence

from harness.core.protocols import Message, ToolCall, ToolResult

Entry = Message | ToolResult


def with_user_memory(instructions: str, document: str, context_window: int) -> str:
    """将用户的跨工作区记忆加入本轮固定前缀，长文可继续检索。"""
    if not document.strip():
        return instructions
    size = min(8192, context_window // 4)
    raw = document.strip().encode()
    excerpt = raw[:size].decode(errors="ignore")
    if len(raw) > size:
        excerpt += "\n（节选，更多主题可用 search_memory 查询。）"
    return f"{instructions}\n\n以下是用户 MEMORY.md 中跨工作区共享的参考资料：\n{excerpt}"


def system_prefix(messages: Sequence[Entry]) -> int:
    """返回开头连续系统消息的数量。"""
    for index, item in enumerate(messages):
        if not isinstance(item, Message) or item.role != "system":
            return index
    return len(messages)


def start_messages(prompt: str, history: Sequence[Entry], system_prompt: str | None) -> tuple[list[Entry], int]:
    """将本轮目标接在历史之后。显式指定的系统指令取代旧系统前缀。"""
    messages = list(history)
    if system_prompt is not None:
        messages[:system_prefix(messages)] = [Message("system", system_prompt)]
    history_size = len(messages)
    messages.append(Message("user", prompt))
    return messages, history_size


def resume_messages(saved: Sequence[Entry], history_size: int, latest: Sequence[Entry]) -> tuple[list[Entry], int]:
    """接入最新对话，保留原任务的目标、助手调用和已有工具结果。"""
    history = list(latest)
    if not system_prefix(history):
        history[:0] = saved[:system_prefix(saved)]
    return [*history, *saved[history_size:]], len(history)


def assistant_call_ids(reply: Message) -> set[str]:
    """检查助手回复及其工具调用，返回本组预期收到的结果 ID。"""
    if reply.role != "assistant" or not (reply.calls or reply.text.strip()):
        raise ValueError("模型回复为空或角色无效。")
    ids = {call.id for call in reply.calls}
    if "" in ids or len(ids) != len(reply.calls):
        raise ValueError("工具调用必须具有非空且唯一的 ID。")
    return ids


def record_tool_result(messages: list[Entry], call: ToolCall, result: ToolResult) -> None:
    """把成功、拒绝或人工核对结果记在对应的调用下。"""
    if result.tool_call_id != call.id:
        raise ValueError("工具结果与待处理的调用 ID 不匹配。")
    messages.append(result)
