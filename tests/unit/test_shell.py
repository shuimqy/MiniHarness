"""验证 Shell 注册、审批和异常语义，单元测试不启动本机命令。"""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from harness.core.protocols import ToolCall
from harness.security.policy import Decision, PermissionMode
from harness.security.sandbox import CommandResult, SandboxUnavailable
from harness.tools.registry import ToolRegistry
from harness.tools.shell.command import Shell
from service.config import tools_for


class ShellTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.tool = Shell(Path.cwd(), self.backend)
        self.registry = ToolRegistry([self.tool])
        self.call = ToolCall("call", "shell", json.dumps({"command": "ver", "files": ["file.txt"]}))

    def test_registration_defaults_to_windows_and_respects_override(self):
        with patch.dict(os.environ):
            os.environ.pop("HARNESS_SHELL", None)
            registry = tools_for(Path.cwd())
            self.assertEqual("shell" in {t.name for t in registry.tools}, os.name == "nt")
            if os.name == "nt":
                self.assertEqual(registry.permission(self.call), Decision.ASK)
            for setting in ("0", "", "invalid", "1"):
                os.environ["HARNESS_SHELL"] = setting
                self.assertEqual("shell" in {t.name for t in tools_for(Path.cwd()).tools},
                                 os.name == "nt" and setting == "1")
                readonly = tools_for(Path.cwd(), mode=PermissionMode.READ_ONLY)
                self.assertNotIn("shell", {t.name for t in readonly.tools})
                self.assertFalse(readonly.execute(self.call, approved=True).success)

    def test_permission_and_replay(self):
        self.assertEqual(self.registry.permission(self.call), Decision.ASK)
        self.assertFalse(self.registry.replay_safe(self.call))
        self.assertFalse(self.registry.execute(self.call).success)
        readonly = ToolRegistry([self.tool], mode=PermissionMode.READ_ONLY)
        self.assertFalse(readonly.execute(self.call, approved=True).success)
        self.backend.shell.assert_not_called()
        self.backend.shell.return_value = CommandResult(0, "ok", False)
        self.assertTrue(self.registry.execute(self.call, approved=True).success)
        self.backend.shell.assert_called_once_with(Path.cwd(), "ver", ["file.txt"], timeout_ms=10000)

    def test_model_cannot_override_policy(self):
        for params in ({"files": ["../secret"]}, {"command": "a\nb"}, {"network": True}, {"cwd": "."}):
            call = ToolCall("x", "shell", json.dumps({"command": "ver", **params}))
            self.assertFalse(self.registry.execute(call, approved=True).success)
        self.backend.shell.assert_not_called()

    def test_exit_code_unavailable_and_timeout(self):
        self.backend.shell.return_value = CommandResult(5, "failed", True)
        result = self.registry.execute(self.call, approved=True)
        self.assertFalse(result.success)
        self.assertIn("failed", result.content)
        self.assertIn("截断", result.content)
        self.backend.shell.side_effect = SandboxUnavailable("禁止访问")
        self.assertFalse(self.registry.execute(self.call, approved=True).success)
        self.backend.shell.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.registry.execute(self.call, approved=True)
