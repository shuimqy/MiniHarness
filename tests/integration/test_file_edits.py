"""通过 App Server 和真实文件验证单次编辑审批及崩溃后的核对。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from harness.core.protocols import Message, ModelResponse, ToolCall
from harness.persistence.store import Store
from harness.runtime.worker import execute
from harness.security.policy import PermissionMode
from interfaces.cli.main import _confirm
from service.app_server import AppServer
from service.config import tools_for
from service.protocol import RequestError


class FileEditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "score.py"
        self.original = b"\xef\xbb\xbfdef passes(score):\r\n    return score > 60\r\n"
        self.path.write_bytes(self.original)
        self.store = Store(self.root / "runs.sqlite3")
        self.app = AppServer(self.store)
        self.registry = tools_for(self.root)
        self.model = Mock()
        self.run_id = self.app.request("turn/start", {"prompt": "修正及格边界", "session_id": "edit"})["run_id"]
        self.args = {"path": "score.py", "old_text": "> 60", "new_text": ">= 60"}
        self.reply = Message("assistant", calls=(ToolCall("edit", "edit_file", json.dumps(self.args)),))
        self.model.respond.side_effect = [ModelResponse(self.reply, 10), ModelResponse(Message("assistant", "完成"), 10)]

    def request(self, method, **params):
        return self.app.request("turn/" + method, {"run_id": self.run_id, **params})

    def work(self):
        self.assertEqual(self.store.claim(), self.run_id)
        execute(self.store, self.run_id, self.model, self.registry)
        return self.request("status")

    def test_preview_then_deny(self):
        pending = self.work()["pending"]
        self.assertIn("-    return score > 60", pending["preview"]["diff"])
        self.assertIn("+    return score >= 60", pending["preview"]["diff"])
        with patch("builtins.input", return_value=""), patch("builtins.print"):
            self.assertFalse(_confirm(pending))
        self.request("approve", binding=pending["binding"], allow=False)
        self.assertEqual(self.work()["status"], "completed")
        self.assertEqual(self.original, self.path.read_bytes())

    def test_change_requires_fresh_preview_then_writes_once(self):
        first = self.work()["pending"]
        changed = self.original + b"# comment\r\n"
        self.path.write_bytes(changed)
        self.request("approve", binding=first["binding"], allow=True)
        second = self.work()["pending"]
        self.assertNotEqual(first["binding"], second["binding"])
        self.assertIn("# comment", second["preview"]["diff"])
        self.assertEqual(self.path.read_bytes(), changed)
        with self.assertRaises(RequestError):
            self.request("approve", binding=first["binding"], allow=True)
        self.request("approve", binding=second["binding"], allow=True)
        self.assertEqual(self.work()["status"], "completed")
        self.assertEqual(self.path.read_bytes(), changed.replace(b"> 60", b">= 60"))
        self.assertEqual([e["kind"] for e in self.request("events")["events"]].count("tool_completed"), 1)

    def test_restart_in_read_only_mode_blocks_previously_approved_edit(self):
        pending = self.work()["pending"]
        self.request("approve", binding=pending["binding"], allow=True)
        self.registry = tools_for(self.root, mode=PermissionMode.READ_ONLY)
        with patch("harness.tools.filesystem.edit_file.EditFile.preview", side_effect=AssertionError("只读模式不预览")):
            self.assertEqual(self.work()["status"], "completed")
        self.assertFalse(self.model.respond.call_args.args[0][-1].success)
        self.assertEqual(self.original, self.path.read_bytes())

    def test_two_edits_in_one_reply_require_two_decisions(self):
        second = ToolCall("second", "edit_file", json.dumps(dict(self.args, old_text=">= 60", new_text=">= 61")))
        self.model.respond.side_effect = [
            ModelResponse(Message("assistant", calls=(*self.reply.calls, second)), 10),
            ModelResponse(Message("assistant", "完成"), 10),
        ]
        first = self.work()["pending"]
        self.request("approve", binding=first["binding"], allow=True)
        pending = self.work()["pending"]
        self.assertEqual(pending["id"], "second")
        self.assertNotEqual(pending["binding"], first["binding"])
        self.request("approve", binding=pending["binding"], allow=False)
        self.assertEqual(self.work()["status"], "completed")
        self.assertEqual(self.path.read_bytes(), self.original.replace(b"> 60", b">= 60"))

    def test_recovery_tools_preserve_read_only_policy(self):
        self.store.interrupt(self.run_id)
        new_run = self.app.request("turn/start", {"prompt": "继续吧", "session_id": "edit"})["run_id"]
        registry = self.app.tools_for_run(self.store.snapshot(new_run),
                                          tools_for(self.root, mode=PermissionMode.READ_ONLY))
        self.assertIn("resume_task", {tool.name for tool in registry.tools})
        result = registry.execute(self.reply.calls[0], approved=True)
        self.assertFalse(result.success)
        self.assertEqual(self.original, self.path.read_bytes())

    def test_recovery_tools_keep_file_read_approval(self):
        self.store.interrupt(self.run_id)
        run_id = self.app.request("turn/start", {"prompt": "继续", "session_id": "edit"})["run_id"]
        registry = self.app.tools_for_run(self.store.snapshot(run_id), tools_for(self.root, approve_reads=True))
        self.assertIn("resume_task", {tool.name for tool in registry.tools})
        call = ToolCall("read", "read_file", json.dumps({"path": self.path.name}))
        self.assertTrue(registry.prepare(call).needs_approval)
        self.assertFalse(registry.execute(call).success)
        self.assertTrue(registry.execute(call, approved=True).success)

    def test_read_only_restart_retires_old_approval_prompt(self):
        pending = self.work()["pending"]
        self.registry = tools_for(self.root, mode=PermissionMode.READ_ONLY)
        self.store.recover(self.registry)
        with self.assertRaises(RequestError):
            self.request("approve", binding=pending["binding"], allow=True)
        self.assertEqual(self.work()["status"], "completed")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_crash_after_file_replace_waits_for_manual_result(self):
        pending = self.work()["pending"]
        self.request("approve", binding=pending["binding"], allow=True)
        save = self.store.save

        def crash(row, state, status, event, error=""):
            if event == "tool_completed":
                raise SystemExit("模拟进程在提交前退出")
            return save(row, state, status, event, error)

        with patch.object(self.store, "save", crash), self.assertRaises(SystemExit):
            self.work()
        self.store = Store(self.store.path)
        self.app = AppServer(self.store)
        self.store.recover(self.registry)
        uncertain = self.request("status")
        self.assertEqual(uncertain["status"], "uncertain")
        self.assertEqual(uncertain["pending"], pending)
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.path.read_bytes(), self.original.replace(b"> 60", b">= 60"))
        self.request("resume", binding=pending["binding"], success=True, result="已核对文件。")
        with patch("harness.tools.filesystem.edit_file.EditFile.execute", side_effect=AssertionError("重复写入")):
            self.assertEqual(self.work()["status"], "completed")

    def test_edit_rejects_ambiguous_or_missing_text_and_restricted_paths(self):
        self.path.write_text("aaaa", encoding="utf-8")
        secret = self.root / ".env"
        secret.write_text("aaaa", encoding="utf-8")
        for filename, old in [("score.py", "aaa"), ("score.py", "missing"), (".env", "aaaa"),
                              ("../outside", "aaaa")]:
            with self.subTest(filename=filename, old=old):
                call = ToolCall("edit", "edit_file", json.dumps(dict(self.args, path=filename, old_text=old)))
                result = self.registry.preview(call, self.registry.validate(call))
                self.assertFalse(result.success)
        self.assertEqual(self.path.read_text(), "aaaa")
        self.assertEqual(secret.read_text(), "aaaa")
