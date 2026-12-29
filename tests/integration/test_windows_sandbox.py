"""在 Windows 宿主机显式运行，避免在受限 CI 内嵌套 AppContainer。"""

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt" and os.getenv("MINIHARNESS_TEST_APPCONTAINER") == "1",
                     "需要显式启用 Windows AppContainer 实机测试")
class WindowsSandboxTests(unittest.TestCase):
    def setUp(self):
        from harness.security.sandbox.windows import WindowsSandbox

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "sandbox"
        self.box = WindowsSandbox(self.home)
        self.system = Path(os.environ["SystemRoot"]) / "System32"

    def cmd(self, command, timeout_ms=5000):
        return self.box.run(self.system / "cmd.exe", ["/d", "/s", "/c", command], timeout_ms=timeout_ms)

    def test_exit_and_filtered_environment(self):
        with patch.dict(os.environ, {"MINIHARNESS_CANARY": "private"}):
            self.assertEqual(self.cmd("if defined MINIHARNESS_CANARY (exit 1) else (exit 37)"), 37)

    def test_scratch_is_writable(self):
        self.assertEqual(self.cmd("echo hello>probe.txt && if exist probe.txt exit 37"), 37)

    def test_sibling_is_private_even_for_child(self):
        with tempfile.TemporaryDirectory() as other:
            target = Path(other) / "private.txt"
            target.write_text("private")
            relative = target
            self.assertEqual(self.cmd(f"if exist {relative} (exit 1) else (exit 37)"), 37)
            self.assertEqual(self.cmd(f"echo changed>>{relative} || exit 37"), 37)
            self.assertEqual(target.read_text(), "private")
            # 由子进程的 type 命令打开文件，父进程仅负责重定向输出。
            self.assertEqual(self.cmd("echo private>local.txt && cmd.exe /d /c type local.txt >copy.txt"), 0)
            self.assertEqual(self.cmd(f"cmd.exe /d /c type {relative} >copy.txt"), 1)

    def test_timeout(self):
        with self.assertRaises(TimeoutError):
            self.cmd("for /l %i in (1,1,2147483647) do @rem", timeout_ms=100)

    def test_no_loopback_connection(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(0.2)
            port = listener.getsockname()[1]
            result = self.box.run(self.system / "curl.exe",
                                  ["-q", "--max-time", "2", f"http://127.0.0.1:{port}/"])
            self.assertIn(result, (7, 28))
            with self.assertRaises(TimeoutError):
                listener.accept()

    def test_missing_program_never_falls_back(self):
        with self.assertRaises(OSError):
            self.box.run(self.system / "MiniHarnessDoesNotExist.exe", [])

    def test_shell_uses_real_file_and_revokes_access(self):
        from harness.security.sandbox import SandboxUnavailable

        with tempfile.TemporaryDirectory(prefix="shell test ") as other:
            root = Path(other)
            source = root / "input.txt"
            source.write_text("visible")
            (root / ".env").write_text("secret")
            (root / "other.txt").write_text("private")

            def acl():
                return subprocess.check_output([self.system / "icacls.exe", source])

            before = acl()
            with self.assertRaises(SandboxUnavailable):
                self.box.shell(root, "exit 0", ["input.txt", ".env"], timeout_ms=3000)
            self.assertEqual(before, acl())
            result = self.box.shell(root, r'find /v "" < "%WORKSPACE%\input.txt"', ["input.txt"], timeout_ms=3000)
            self.assertEqual(result.output.strip(), "visible")
            self.assertEqual(result.code, 0)
            self.assertEqual(before, acl())
            for command in (r'echo bad >"%WORKSPACE%\input.txt"', r'find /v "" < "%WORKSPACE%\.env"',
                            r'find /v "" < "%WORKSPACE%\other.txt"', r'echo x >"%WORKSPACE%\new.txt"'):
                result = self.box.shell(root, command, ["input.txt"], timeout_ms=3000)
                self.assertNotEqual(result.code, 0, result)
                self.assertNotIn("secret", result.output)
            self.assertFalse((root / "new.txt").exists())
            self.assertEqual(source.read_text(), "visible")
            with self.assertRaises(TimeoutError):
                self.box.shell(root, "for /l %i in (1,1,2147483647) do @rem", ["input.txt"], timeout_ms=100)
            self.assertEqual(before, acl())

    def test_shell_output_limit_and_stderr(self):
        with tempfile.TemporaryDirectory() as other:
            root = Path(other)
            result = self.box.shell(root, "echo diagnostic 1>&2 & exit 5", [], timeout_ms=3000)
            self.assertEqual(result.code, 5)
            self.assertIn("diagnostic", result.output)
            result = self.box.shell(root, "for /l %i in (1,1,3000) do @echo example", [], timeout_ms=5000)
            self.assertTrue(result.truncated)
            self.assertEqual(len(result.output), 16384)

    def test_runtime_approval_to_real_shell(self):
        self._run_shell("ask")

    def test_runtime_auto_to_real_shell(self):
        self._run_shell("auto")

    def _run_shell(self, mode):
        from harness.security.profiles import PermissionMode
        from unittest.mock import Mock

        from harness.core.protocols import Message, ModelResponse, ToolCall
        from harness.runtime.loop import run
        from service.config import tools_for

        with tempfile.TemporaryDirectory() as other, patch.dict(os.environ):
            os.environ.pop("HARNESS_SHELL", None)
            model = Mock()
            call = ToolCall("cmd", "shell", '{"command":"echo harness-probe"}')
            model.respond.side_effect = [
                ModelResponse(Message("assistant", calls=(call,)), 10),
                ModelResponse(Message("assistant", "完成"), 10),
            ]
            approve = Mock(return_value=True)
            with patch("harness.security.sandbox.windows.WindowsSandbox", return_value=self.box):
                run("验证", model, tools_for(Path(other)).for_mode(PermissionMode(mode)), approve=approve)
            if mode == "ask":
                approve.assert_called_once_with(call)
            else:
                approve.assert_not_called()
            result = model.respond.call_args.args[0][-1]
            self.assertTrue(result.success)
            self.assertIn("harness-probe", result.content)

    def test_abrupt_exit_around_grant_and_revoke(self):
        """子进程跳过 finally 退出，重启后按真实 ACL 核对账本。"""
        from harness.security.sandbox.ledger import PermissionLedger
        from harness.security.sandbox import SandboxUnavailable

        script = """
import os, sys
from pathlib import Path
from harness.security.sandbox.windows import WindowsSandbox
from harness.security.sandbox.ledger import PermissionLedger
from harness.security.sandbox import _access
home, point = sys.argv[1:]
original = PermissionLedger.mark
def stop(self, session, path, status):
    if status == point:
        os._exit(71)
    original(self, session, path, status)
PermissionLedger.mark = stop
if point == 'BEFORE':
    _access._change = lambda *args: os._exit(71)
WindowsSandbox(Path(home)).shell(Path(home).parent, "exit 0", ["example.txt"], timeout_ms=500)
"""
        target = self.home.parent / "example.txt"
        target.write_text("sample")
        def acl():
            return subprocess.check_output([self.system / "icacls.exe", target])
        before = acl()
        for point, status in (("BEFORE", "PENDING"), ("GRANTED", "PENDING"),
                              ("REVOKING", "GRANTED"), ("REVOKED", "REVOKING")):
            with self.subTest(point=point):
                child = subprocess.run([sys.executable, "-c", script, str(self.home), point], timeout=20)
                self.assertEqual(child.returncode, 71)
                with PermissionLedger.locked(self.home) as ledger:
                    row, = ledger.unfinished()
                    self.assertEqual(ledger.pending(row["id"])[0]["status"], status)
                    self.assertEqual(acl() != before, point in ("GRANTED", "REVOKING"))
                if point == "GRANTED":
                    # 恢复时同名新文件不可被修改。恢复原文件后允许重试。
                    moved = target.with_suffix(".old")
                    target.rename(moved)
                    target.write_text("replacement")
                    replacement = acl()
                    try:
                        self.assertEqual(self.box.recover(), [row["id"]])
                        self.assertEqual(acl(), replacement)
                        with self.assertRaises(SandboxUnavailable):
                            self.cmd("exit 0")
                    finally:
                        moved.replace(target)
                from service.config import recover_sandbox
                with patch.dict(os.environ, HARNESS_SHELL="0"), patch(
                    "harness.security.sandbox.windows.WindowsSandbox", return_value=self.box
                ):
                    self.assertIsNone(recover_sandbox())
                self.assertEqual(acl(), before)
                self.assertEqual(self.box.recover(), [])
                self.assertEqual(acl(), before)
                self.assertFalse((self.home / row["id"]).exists())

    def test_timeout_kills_child_before_revoking(self):
        from harness.security.sandbox import windows
        import ctypes as c
        api = windows.api
        original = windows._capture
        children = []
        def observe(process, reader, timeout_ms, limit):
            # 作业活动时另一服务不能启动恢复。
            from harness.security.sandbox.ledger import PermissionLedger
            from harness.security.sandbox import SandboxUnavailable
            with self.assertRaises(SandboxUnavailable):
                with PermissionLedger.locked(self.home):
                    self.fail("同一用户不能同时恢复正在运行的会话")
            return original(process, reader, timeout_ms, limit)

        def observe_job(job):
            data = api.JobAccounting()
            api.check(api.query_job(job, 1, c.byref(data), c.sizeof(data), None))
            children.append(data.total)
            original_wait(job)
            api.check(api.query_job(job, 1, c.byref(data), c.sizeof(data), None))
            self.assertEqual(data.active, 0)

        original_wait = windows.wait_empty
        with patch.object(windows, "_capture", observe), patch.object(windows, "wait_empty", observe_job):
            with self.assertRaises(TimeoutError):
                self.cmd("cmd.exe /d /c for /l %i in (1,1,2147483647) do @rem", timeout_ms=500)
        self.assertGreaterEqual(children[0], 2)

    def test_existing_app_package_grant_blocks_launch(self):
        from harness.security.sandbox import SandboxUnavailable

        with tempfile.TemporaryDirectory() as other:
            root = Path(other)
            secret = root / ".env"
            secret.write_text("test-only")
            acl = [self.system / "icacls.exe", secret]
            subprocess.check_output([*acl, "/grant", "*S-1-15-2-1:R"])
            before = subprocess.check_output(acl)
            with self.assertRaises(SandboxUnavailable):
                self.box.shell(root, "exit 0", [], timeout_ms=1000)
            self.assertEqual(before, subprocess.check_output(acl))

    def test_crash_before_ready_and_distinct_identities(self):
        from harness.security.sandbox.ledger import PermissionLedger
        from harness.security.sandbox.session import SandboxSession
        with PermissionLedger.locked(self.home) as ledger:
            abandoned = SandboxSession.create(ledger)
            abandoned.scratch.mkdir()
        self.assertEqual(self.box.recover(), [])
        self.assertFalse(abandoned.scratch.exists())
        self.cmd("exit 0")
        self.cmd("exit 0")
        with PermissionLedger.locked(self.home) as ledger:
            identities = ledger.db.execute("SELECT DISTINCT sid FROM sessions WHERE sid IS NOT NULL").fetchall()
            self.assertEqual(len(identities), 2)
            self.assertFalse(ledger.unfinished())
