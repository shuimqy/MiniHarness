"""验证预算裁剪、工具消息配对及恢复后的模型输入。"""

import json
import unittest
from dataclasses import asdict
from unittest.mock import Mock

from harness.context.selection import request_messages
from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.recovery.checkpoint import freeze_checkpoint, restore_checkpoint
from harness.runtime.engine import advance
from harness.runtime.errors import BudgetExceeded
from harness.runtime.state import State
from harness.tools.registry import ToolRegistry


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry([])
        self.system = Message("system", "系统指令")
        self.calls = Message("assistant", calls=(ToolCall("a", "one", "{}"), ToolCall("b", "two", "{}")))
        self.results = (ToolResult("a", "成功", True), ToolResult("b", "拒绝", False))

    def test_selected_window_survives_checkpoint_and_keeps_whole_turns(self):
        recent = [Message("user", "查询"), self.calls, *self.results, Message("assistant", "查完了")]
        history = [self.system, Message("user", "旧问题"), Message("assistant", "旧" * 500), *recent]
        state = State.start("新问题", history)
        expected = (self.system, *recent, Message("user", "新问题"))
        size = len(json.dumps([[asdict(m) for m in expected], []], ensure_ascii=False).encode()) + 64
        state.max_tokens = size + 100
        model = Mock()
        model.respond.return_value = ModelResponse(Message("assistant", "完成"), 12)
        advance(state, model, self.registry)
        state = State.load(state.dump())
        self.assertEqual(state.output_limit, 100)
        advance(state, model, self.registry)
        self.assertEqual(model.respond.call_args.args[0], expected)
        self.assertEqual(state.messages[:-2], history)

        # 只差一个单位也要整轮移除，不能只留下结果或其中一个调用。
        state = State.start("新问题", history, max_tokens=size)
        advance(state, model, self.registry)
        advance(state, model, self.registry)
        self.assertEqual(model.respond.call_args.args[0], (self.system, expected[-1]))

    def test_required_system_and_current_tool_results_cannot_be_trimmed(self):
        state = State.start("任务", system_prompt=self.system.text, max_tokens=300)
        state.messages.extend([self.calls, self.results[0], ToolResult("b", "x" * 1000, True)])
        model = Mock()
        with self.assertRaises(BudgetExceeded):
            advance(state, model, self.registry)
        model.respond.assert_not_called()
        self.assertEqual(len(state.messages), 5)

    def test_resume_uses_latest_history_once_and_keeps_pending_results(self):
        state = State.start("原任务", system_prompt=self.system.text)
        state.messages.extend([self.calls, *self.results])
        freeze_checkpoint(state, state.deadline - 30)
        latest = [self.system, Message("user", "插话"), Message("assistant", "答复")]
        restore_checkpoint(state, latest)
        self.assertEqual(state.messages, [*latest, Message("user", "原任务"), self.calls, *self.results])
        self.assertEqual(state.history_size, len(latest))
        self.assertEqual(request_messages(state.messages, 0), tuple(state.messages))

    def test_legacy_request_checkpoint_defaults_to_full_input(self):
        state = State.start("任务", [Message("user", "之前"), Message("assistant", "完成")])
        advance(state, Mock(), self.registry)
        saved = json.loads(state.dump())
        del saved["request_start"]
        restored = State.load(json.dumps(saved))
        self.assertEqual(request_messages(restored.messages, restored.request_start), tuple(state.messages))

    def test_unmatched_or_incomplete_tool_groups_are_rejected(self):
        for group in [[self.results[0]], [self.calls, self.results[0]],
                      [self.calls, self.results[0], self.results[0]]]:
            with self.subTest(group=group), self.assertRaises(ValueError):
                request_messages([self.system, Message("user", "任务"), *group], 0)
