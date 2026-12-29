"""通过 App Server 和真实任务队列验证会话权限、切换与旧审批失效。"""

import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from harness.core.protocols import Message, ModelResponse, ToolCall
from harness.persistence.store import Store
from harness.runtime.engine import advance
from harness.runtime.state import State
from harness.runtime.worker import run_queue
from harness.security.policy import Decision, PermissionMode
from harness.tools.registry import ToolRegistry
from harness.tools.shell.command import Shell
from interfaces.cli.main import chat
from service.app_server import AppServer
from service.config import tools_for
from service.protocol import RequestError


class PermissionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "example.txt"
        self.file.write_text("before")
        self.store = Store(self.root / "test.sqlite3", workspace=self.root)
        self.app = AppServer(self.store)
        self.registry = tools_for(self.root)
        self.edit = ToolCall("e", "edit_file", json.dumps({
            "path": self.file.name, "old_text": "before", "new_text": "after",
        }))
        self.reply = ModelResponse(Message("assistant", calls=(self.edit,)), 20)
        self.answer = ModelResponse(Message("assistant", "完成"), 10)
        self.model = Mock()
        self.model.respond.side_effect = [self.reply, self.answer]

    def mode(self, mode=None, session="first"):
        if mode:
            return self.app.request("permissions/set", {"session_id": session, "mode": mode})["mode"]
        return self.app.request("permissions/get", {"session_id": session})["mode"]

    def work(self):
        run_queue(self.store, lambda _: self.model, self.registry, Event(),
                  once=True, prepare_tools=self.app.tools_for_run)

    def test_cli_session_switch_and_persistence(self):
        with patch("builtins.input", side_effect=["/permissions", "3", "/exit"]), patch("builtins.print"), \
                patch("sys.stdin.isatty", return_value=False):
            chat(self.app, {"session_id": "first"})
        self.app = AppServer(Store(self.store.path, workspace=self.root))
        self.assertEqual(self.mode(), "auto")
        self.assertEqual(self.mode(session="second"), "ask")
        self.assertEqual(self.app.request("session/list", {})["sessions"], [])
        with self.assertRaises(RequestError):
            self.mode("full-access")
        with self.assertRaises(RequestError):
            self.app.request("turn/start", {"prompt": "测试", "mode": "auto"})

    def test_read_only_server_caps_saved_auto_and_forbids_cross_workspace(self):
        self.mode("auto")
        self.app = AppServer(self.store, mode=PermissionMode.READ_ONLY)
        self.assertEqual(self.mode(), "read-only")
        self.assertEqual(len(self.app.request("permissions/list", {})["profiles"]), 1)
        with self.assertRaises(RequestError):
            self.mode("auto")
        self.store.submit("测试", session_id="first")
        self.app = AppServer(Store(self.store.path, workspace=self.root / "other"))
        with self.assertRaises(RequestError):
            self.mode("ask")

    def test_auto_edit_and_long_term_memory(self):
        self.mode("auto")
        run = self.store.submit("编辑文件", session_id="first")
        self.work()
        self.assertEqual(self.store.public(run)["status"], "completed")
        self.assertEqual(self.file.read_text(), "after")
        tools = self.registry.for_mode(PermissionMode.AUTO)
        self.assertEqual(tools.permission(ToolCall("m", "remember", '{"topic":"x","content":"y"}')), Decision.ASK)
        self.assertEqual(tools.permission(ToolCall("f", "forget_memory", '{"topic":"x","content":"y"}')), Decision.ASK)
        self.assertEqual(self.registry.permission(self.edit), Decision.ASK)
        self.assertEqual(self.registry.permission(ToolCall("r", "read_file", '{"path":"example.txt"}')), Decision.ALLOW)

    def test_inflight_downgrade_rechecks_before_invocation(self):
        self.mode("auto")
        run = self.store.submit("编辑文件", session_id="first")
        def respond(messages, tools, **kwargs):
            if len(messages) == 1:
                self.mode("read-only")
                return self.reply
            self.assertFalse(messages[-1].success)
            self.assertNotIn("shell", {t.name for t in tools})
            return self.answer
        self.model.respond.side_effect = respond
        self.work()
        self.assertEqual(self.store.public(run)["status"], "completed")
        self.assertEqual(self.file.read_text(), "before")

    def test_same_mode_keeps_request_then_downgrade_revokes_queued_approval(self):
        run = self.store.submit("编辑文件", session_id="first")
        self.work()
        pending = self.store.public(run)["pending"]
        self.mode("ask")
        self.assertEqual(self.store.public(run)["pending"], pending)
        self.app.request("turn/approve", {"run_id": run, "allow": True, "binding": pending["binding"]})
        self.mode("read-only")
        self.work()
        self.assertEqual(self.store.public(run)["status"], "completed")
        self.assertFalse(self.model.respond.call_args.args[0][-1].success)
        self.assertEqual(self.file.read_text(), "before")

    def test_pending_approval_cannot_be_reused_after_upgrade(self):
        run = self.store.submit("编辑文件", session_id="first")
        self.work()
        pending = self.store.public(run)["pending"]
        self.mode("auto")
        with self.assertRaises(RequestError):
            self.app.request("turn/approve", {"run_id": run, "allow": True, "binding": pending["binding"]})
        self.work()
        self.assertFalse(self.model.respond.call_args.args[0][-1].success)
        self.assertEqual(self.file.read_text(), "before")

    def test_auto_edit_does_not_rebase_on_changed_file(self):
        state = State.start("编辑")
        tools = self.registry.for_mode(PermissionMode.AUTO)
        for event in ["model_started", "model_replied", "tool_started"]:
            self.assertEqual(advance(state, self.model, tools), event)
        self.file.write_text("before changed")
        self.assertEqual(advance(state, self.model, tools), "tool_rejected")
        self.assertEqual(self.file.read_text(), "before changed")

    def test_only_simple_sandbox_commands_are_automatic(self):
        sandbox = Mock()
        registry = ToolRegistry([Shell(self.root, sandbox)], mode=PermissionMode.AUTO)
        def call(command, files=()):
            return ToolCall("s", "shell", json.dumps({"command": command, "files": list(files)}))
        for cmd in ("VER", "cd", "echo ok"):
            self.assertEqual(registry.permission(call(cmd)), Decision.ALLOW)
        for request in (call("ver", [self.file.name]), call("echo %PATH%"), call("echo ok & ver"),
                        call("ver > output.txt"), call("cmd /c ver"), call("unknown"), call("echo !VAR!")):
            self.assertEqual(registry.permission(request), Decision.ASK)
            self.assertFalse(registry.execute(request).success)
        sandbox.shell.assert_not_called()
