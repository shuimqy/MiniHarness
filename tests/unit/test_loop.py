import json
import unittest

import httpx
from openai import OpenAI

from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.models.deepseek import DeepSeek
from harness.runtime.errors import StepLimitExceeded
from harness.runtime.loop import run
from harness.tools.math.add import Add


class ScriptedModel:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.requests = []

    def respond(self, messages, tools, *, max_output_tokens, timeout) -> ModelResponse:
        self.requests.append(messages)
        return ModelResponse(next(self.replies))


class LoopTests(unittest.TestCase):
    def test_direct_answer(self):
        model = ScriptedModel(Message("assistant", "hello"))
        self.assertEqual(run("hi", model), "hello")
        self.assertEqual(model.requests, [(Message("user", "hi"),)])

    def test_multiple_calls_keep_ids_and_assistant_text(self):
        reply = Message("assistant", "Adding", (
            ToolCall("first", "add", '{"a":17,"b":25}'),
            ToolCall("second", "add", '{"a":-5,"b":3}'),
        ))
        model = ScriptedModel(reply, Message("assistant", "42 and -2"))
        self.assertEqual(run("calculate", model, [Add()]), "42 and -2")
        self.assertEqual(model.requests[1][1:], (
            reply, ToolResult("first", "42", True), ToolResult("second", "-2", True),
        ))

    def test_invalid_calls_return_errors(self):
        calls = (ToolCall("1", "other", "{}"), ToolCall("2", "add", "{"),
                 ToolCall("3", "add", '{"a":"1","b":2}'))
        model = ScriptedModel(Message("assistant", calls=calls), Message("assistant", "done"))
        run("try", model, [Add()])
        results = model.requests[1][2:]
        self.assertEqual([r.tool_call_id for r in results], ["1", "2", "3"])
        self.assertTrue(all(not r.success for r in results))

    def test_step_limit(self):
        call = ToolCall("1", "add", '{"a":1,"b":2}')
        model = ScriptedModel(Message("assistant", calls=(call,)))
        with self.assertRaises(StepLimitExceeded):
            run("try", model, [Add()], max_steps=1)
        self.assertEqual(len(model.requests), 1)

    def test_deepseek_wire_round_trip(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            self.assertGreater(data["max_tokens"], 0)
            self.assertLess(data["max_tokens"], 2048)
            self.assertTrue(all(0 < seconds <= 20 for seconds in request.extensions["timeout"].values()))
            message = {"role": "assistant", "content": "42"}
            reason = "stop"
            if len(requests) == 1:
                reason = "tool_calls"
                message.update(content=None, tool_calls=[{
                    "id": "abc", "type": "function",
                    "function": {"name": "add", "arguments": '{"a":17,"b":25}'},
                }])
            return httpx.Response(200, json={
                "id": "test", "object": "chat.completion", "created": 0, "model": "test",
                "choices": [{"index": 0, "message": message, "finish_reason": reason}],
                "usage": {"prompt_tokens": 24, "completion_tokens": 10, "total_tokens": 34},
            })

        http_client = httpx.Client(transport=httpx.MockTransport(respond))
        with OpenAI(api_key="test", http_client=http_client) as client:
            model = DeepSeek(client, "test")
            self.assertEqual(run("calculate", model, [Add()], system_prompt="使用工具核对计算。",
                                 max_tokens=2048, timeout=20), "42")
        for request in requests:
            self.assertEqual(request["messages"][0], {"role": "system", "content": "使用工具核对计算。"})
        self.assertEqual(requests[0]["tools"][0]["function"]["parameters"]["required"], ["a", "b"])
        result = requests[1]["messages"][-1]
        self.assertEqual(result["tool_call_id"], "abc")
        self.assertEqual(json.loads(result["content"]), {"success": True, "result": "42"})
