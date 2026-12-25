"""真实 SQLite、JSONL 和 Worker 下的摘要重启、分支与中断测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from harness.context.config import ContextConfig
from harness.core.protocols import Message, ModelResponse
from harness.persistence.store import Store
from harness.runtime.engine import advance
from harness.runtime.worker import execute
from harness.tools.registry import ToolRegistry


class CompactionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.db"
        self.store = Store(self.path)
        self.registry = ToolRegistry([])
        self.context = ContextConfig(2400, 900, 180, 150)
        self.model = Mock()

    def submit(self, text, parent=None):
        return self.store.submit(text, session_id="chat", parent_run_id=parent,
                                 context=self.context, system_prompt="系统")

    def run_task(self, run_id, *answers):
        self.model.respond.side_effect = [ModelResponse(Message("assistant", text), 10) for text in answers]
        self.assertEqual(self.store.claim(), run_id)
        execute(self.store, run_id, self.model, self.registry)
        self.assertEqual(self.store.public(run_id)["status"], "completed")

    def test_branch_uses_only_ancestor_summary_and_preserves_raw_history(self):
        first = self.submit("起点", "")
        self.run_task(first, "长" * 1500)
        left = self.submit("左", first)
        self.run_task(left, "左侧摘要", "完成")
        self.store = Store(self.path)
        self.assertIsNone(self.store.snapshot(left)["checkpoint"])
        child = self.submit("左侧追问", left)
        self.run_task(child, "回答")
        sent = self.model.respond.call_args.args[0]
        self.assertIn("左侧摘要", sent[1].text)
        self.assertFalse(any("长" * 100 in m.text for m in sent))
        right = self.submit("右", first)
        self.run_task(right, "右侧摘要", "完成")
        self.assertNotIn("左侧摘要", str(self.model.respond.call_args_list[-2:]))
        self.assertIn("右侧摘要", self.model.respond.call_args.args[0][1].text)
        turns = self.store.turn_page("chat")["turns"]
        self.assertIn("长" * 1500, str(turns))
        self.assertNotIn("左侧摘要", str(turns))
        self.assertEqual(self.model.respond.call_count, 6)

    def test_checkpoint_after_summary_survives_restart_and_interrupt(self):
        self.run_task(self.submit("起点"), "旧" * 1500)
        run_id = self.submit("新任务")
        self.assertEqual(self.store.claim(), run_id)
        self.model.respond.side_effect = [ModelResponse(Message("assistant", "已完成初始工作"), 21)]
        for expected in ("compaction_started", "compaction_completed"):
            row, state = self.store.execution_state(run_id)
            self.assertEqual(advance(state, self.model, self.registry), expected)
            self.store.save(row, state, "running", expected)
        self.store = Store(self.path)
        self.store.recover(self.registry)
        self.store.interrupt(run_id)
        self.store.resume_interrupted(run_id)
        self.run_task(run_id, "继续成功")
        self.assertIn("已完成初始工作", self.model.respond.call_args.args[0][1].text)
        self.assertEqual(self.store.public(run_id)["reported_tokens"], 31)
        self.store = Store(self.path)
        self.run_task(self.submit("下一轮"), "正常")
        self.assertIn("已完成初始工作", self.model.respond.call_args.args[0][1].text)
        self.assertEqual(self.model.respond.call_count, 4)
