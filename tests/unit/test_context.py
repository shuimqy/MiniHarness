"""验证预算裁剪、工具消息配对及恢复后的模型输入。"""

import json
import unittest
from unittest.mock import Mock

from harness.context.config import ContextConfig, DEFAULT_TASK_TOKENS
from harness.context.tokens import estimate_input
from harness.context.progressive import ProgressiveHistory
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

    def test_progressive_history_reuses_summary_and_resets_on_branch(self):
        summarize = Mock(return_value="已查询")
        policy = ProgressiveHistory(600, summarize)
        old = [Message("user", "旧" * 200), self.calls, *self.results, Message("assistant", "完成")]
        recent = [Message("user", "新"), Message("assistant", "收到")]
        history = [self.system, *old, *recent]
        selected = policy.select(history)
        summarize.assert_called_once_with((), tuple(old))
        self.assertEqual(selected[0], self.system)
        self.assertEqual(selected[1].role, "assistant")
        self.assertEqual(selected[2:], recent)
        self.assertEqual(policy.select(history), selected)
        summarize.assert_called_once()
        self.assertEqual(policy.select(recent), recent)
        self.assertEqual(history, [self.system, *old, *recent])

    def test_oversized_summary_falls_back_to_complete_recent_turn(self):
        policy = ProgressiveHistory(500, lambda prefix, segment: "摘要" * 500)
        recent = [Message("user", "新"), Message("assistant", "收到")]
        old = [Message("user", "旧" * 200), Message("assistant", "完成")]
        self.assertEqual(policy.select([*old, *recent]), recent)

    def test_task_budget_does_not_trim_context(self):
        history = [self.system, Message("user", "旧问题"), Message("assistant", "旧" * 500),
                   Message("user", "查询"), self.calls, *self.results, Message("assistant", "查完了")]
        expected = (*history, Message("user", "新问题"))
        size = estimate_input(expected)
        model = Mock()
        model.respond.return_value = ModelResponse(Message("assistant", "完成"), 12)
        state = State.start("新问题", history, max_tokens=size + 100)
        advance(state, model, self.registry)
        state = State.load(state.dump())
        self.assertEqual(state.output_limit, 100)
        advance(state, model, self.registry)
        self.assertEqual(model.respond.call_args.args[0], expected)
        state = State.start("新问题", history, max_tokens=size)
        with self.assertRaises(BudgetExceeded):
            advance(state, model, self.registry)
        self.assertEqual(tuple(state.messages), expected)
        model.respond.assert_called_once()

    def test_compact_inside_turn_and_update_summary(self):
        config = ContextConfig(2400, 900, 180, 150)
        state = State.start("不能改接口", system_prompt="系统", context=config)
        state.messages.extend([self.calls, ToolResult("a", "早" * 1450, True), self.results[1],
                               self.calls, *self.results])
        original = state.messages.copy()
        model = Mock()
        model.respond.side_effect = [ModelResponse(Message("assistant", "第一份摘要"), 700),
                                     ModelResponse(Message("assistant", "第二份摘要"), 900),
                                     ModelResponse(Message("assistant", "完成"), 50)]
        for index in range(2):
            if index:
                state.messages.extend([self.calls, ToolResult("a", "后" * 1450, True), self.results[1],
                                       self.calls, *self.results])
            self.assertEqual(advance(state, model, self.registry), "compaction_started")
            state = State.load(state.dump())
            self.assertEqual(advance(state, model, self.registry), "compaction_completed")
            inputs, tools = model.respond.call_args.args
            self.assertFalse(tools)
            self.assertLessEqual(estimate_input(inputs) + state.output_limit, config.context_window)
            if not index:
                self.assertEqual(state.messages, original)
                self.assertIn("早" * 100, inputs[-1].text)
            else:
                self.assertNotIn("早" * 100, inputs[-1].text)
                self.assertIn("第一份摘要", inputs[-1].text)
                self.assertIn("后" * 100, inputs[-1].text)
        self.assertEqual(advance(state, model, self.registry), "model_started")
        advance(state, model, self.registry)
        self.assertEqual(model.respond.call_args.args[0], (
            original[0], state.summary.message(), original[1], self.calls, *self.results))
        self.assertEqual(state.actual_tokens, 1650)
        self.assertEqual(state.tokens, 1650)
        self.assertEqual(state.steps, 3)

    def test_invalid_summary_does_not_replace_messages(self):
        for invalid in (Message("assistant", ""), self.calls, Message("assistant", "长" * 300)):
            state = State.start("继续", [Message("user", "旧" * 1500)], context=ContextConfig(2400, 900, 180, 150))
            original = state.messages.copy()
            model = Mock()
            model.respond.return_value = ModelResponse(invalid, 700)
            advance(state, model, self.registry)
            with self.assertRaises(ValueError):
                advance(state, model, self.registry)
            self.assertEqual(state.messages, original)
            self.assertIsNone(state.summary)
            self.assertEqual(state.actual_tokens, 700)

    def test_exact_threshold_and_config_validation(self):
        self.assertEqual(DEFAULT_TASK_TOKENS, 256 * 1024)
        self.assertEqual(ContextConfig().threshold, 112 * 1024)
        with self.assertRaises(ValueError):
            ContextConfig(1000, 300, 600, 100)
        state = State.start("继续", [self.system, Message("user", "旧" * 1500)])
        size = estimate_input(state.messages)
        for delta, expected in ((0, "model_started"), (1, "compaction_started")):
            config = ContextConfig(2400, 2400 - size + delta, 180, 150)
            state = State.start("继续", state.messages[:-1], context=config)
            self.assertEqual(advance(state, Mock(), self.registry), expected)

    def test_large_archive_compacted_in_bounded_batches(self):
        history = [entry for i in range(6) for entry in
                   (Message("user", str(i)), Message("assistant", "很" * 700))]
        config = ContextConfig(2600, 1000, 200, 150)
        state = State.start("继续", history, context=config, max_steps=12)
        model = Mock()
        model.respond.return_value = ModelResponse(Message("assistant", "压缩结果"), 50)
        while state.phase != "completed":
            advance(state, model, self.registry)
        self.assertGreater(state.compactions, 1)
        self.assertEqual(state.messages[:-2], history)
        for call in model.respond.call_args_list:
            self.assertLessEqual(estimate_input(*call.args) + call.kwargs["max_output_tokens"], config.context_window)

    def test_resume_after_insert_invalidates_summary_of_current_turn(self):
        state = State.start("原任务", context=ContextConfig(2400, 900, 180, 150))
        state.messages.extend([self.calls, ToolResult("a", "早" * 1450, True), self.results[1],
                               self.calls, *self.results])
        model = Mock()
        model.respond.return_value = ModelResponse(Message("assistant", "摘要"), 50)
        advance(state, model, self.registry)
        advance(state, model, self.registry)
        self.assertIsNotNone(state.summary)
        freeze_checkpoint(state, state.deadline - 10)
        restore_checkpoint(state, [Message("user", "插话"), Message("assistant", "回答")])
        self.assertIsNone(state.summary)

    def test_default_window_and_budget_with_large_history(self):
        history = [self.system]
        for index in range(120):
            history.extend([Message("user", f"第{index}轮"), Message("assistant", "验" * 1000)])
        state = State.start("汇总进度", history, context=ContextConfig())
        model = Mock()
        model.respond.side_effect = [ModelResponse(Message("assistant", "较早记录已汇总"), 110000),
                                     ModelResponse(Message("assistant", "完成"), 16500)]
        self.assertEqual(advance(state, model, self.registry), "compaction_started")
        self.assertLessEqual(state.reservation, state.context.context_window)
        self.assertEqual(state.output_limit, 4096)
        self.assertEqual(advance(state, model, self.registry), "compaction_completed")
        self.assertEqual(advance(state, model, self.registry), "model_started")
        self.assertEqual(advance(state, model, self.registry), "completed")
        selected = model.respond.call_args.args[0]
        self.assertEqual(selected[:2], (self.system, state.summary.message()))
        self.assertEqual(selected[2:], tuple(state.messages[1 + state.summary.covered:-1]))
        self.assertLessEqual(estimate_input(selected[2:]) - 16, 16384)
        self.assertGreater(estimate_input(selected[2:]), 15000)
        self.assertEqual(state.tokens, 126500)
        self.assertEqual(state.messages[:-2], history)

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
