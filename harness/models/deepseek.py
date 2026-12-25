"""在核心消息协议和 DeepSeek 的 Chat Completions API 之间转换数据。"""

import json
from collections.abc import Sequence

from openai import OpenAI

from harness.core.protocols import Message, ModelResponse, Tool, ToolCall, ToolResult


def _wire_message(message: Message | ToolResult) -> dict:
    """将一条消息或工具结果转换为请求格式，保留工具调用 ID。"""
    if isinstance(message, ToolResult):
        payload = {"success": message.success, "result": message.content}
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": json.dumps(payload, ensure_ascii=False),
        }
    item = {"role": message.role, "content": message.text}
    if message.calls:
        item["tool_calls"] = [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in message.calls
        ]
    return item


class DeepSeek:
    """通过传入的 OpenAI SDK 客户端调用指定的 DeepSeek 模型。"""

    def __init__(self, client: OpenAI, model: str):
        self.client = client
        self.model = model

    def respond(
        self,
        messages: Sequence[Message | ToolResult],
        tools: Sequence[Tool],
        *,
        max_output_tokens: int,
        timeout: float,
    ) -> ModelResponse:
        """发送消息和工具定义，解析模型回复、工具调用与 Token 用量。"""
        definitions = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters.model_json_schema(),
                },
            }
            for tool in tools
        ]
        completion = self.client.chat.completions.create(
            model=self.model, messages=[_wire_message(m) for m in messages],
            tools=definitions or None, extra_body={"thinking": {"type": "disabled"}},
            max_tokens=max_output_tokens, timeout=min(45, timeout),
        )
        choice = completion.choices[0]
        # 只有正常停止或明确发起工具调用时，回复才可交给执行循环。
        if choice.finish_reason not in {"stop", "tool_calls"}:
            raise ValueError(f"模型回复不完整，结束原因是 {choice.finish_reason}。")
        answer = choice.message
        calls = tuple(ToolCall(c.id, c.function.name, c.function.arguments) for c in answer.tool_calls or ())
        usage = completion.usage
        return ModelResponse(Message("assistant", answer.content or "", calls),
                             total_tokens=usage.total_tokens if usage else None,
                             completion_tokens=usage.completion_tokens if usage else None)
