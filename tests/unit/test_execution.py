import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.runtime.loop import run
from harness.tools.filesystem.read_file import ReadArguments, ReadFile
from service.config import tools_for


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.reader = ReadFile(self.root)

    def test_read_pages_and_bounds(self):
        (self.root / "源码.txt").write_text("甲\n乙\n丙", encoding="utf-8-sig")
        read = lambda start, count: json.loads(self.reader.execute(ReadArguments(path="源码.txt", start=start, count=count)))
        self.assertEqual(read(1, 2), {"行": ["1  甲", "2  乙"], "下一行": 3})
        self.assertEqual(read(3, 2), {"行": ["3  丙"], "下一行": None})
        self.assertEqual(read(5, 2)["行"], [])

    def test_sensitive_and_binary(self):
        for name, data in [("id_rsa", b"key"), ("sample", b"\x00"), (".env", b"secret"), ("large", b"a"*1048577)]:
            (self.root / name).write_bytes(data)
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.reader.execute(ReadArguments(path=name))

    def test_read_outside_link_and_parent(self):
        with tempfile.TemporaryDirectory() as external:
            path = Path(external)
            (path / "sample.txt").write_text("外部", encoding="utf-8")
            link = self.root / "外部链接"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(path), str(link))
            else:
                link.symlink_to(path, target_is_directory=True)
            for name in ("外部链接/sample.txt", os.path.relpath(path / "sample.txt", self.root)):
                with self.assertRaisesRegex(ValueError, "超出"):
                    self.reader.execute(ReadArguments(path=name))

    def test_budgets_and_cancel(self):
        model = Mock()
        for kwargs in [{"max_tokens": 1}, {"cancelled": lambda: True}]:
            with self.assertRaises(ValueError):
                run("test", model, **kwargs)
        model.respond.assert_not_called()
        with patch("harness.runtime.state.time.time", side_effect=[1, 4]):
            with self.assertRaisesRegex(ValueError, "超时"):
                run("test", model, timeout=2)

    def test_denied_call_does_not_open_file(self):
        registry = tools_for(self.root, approve_reads=True)
        call = ToolCall("c", "read_file", '{"path":"example"}')
        class Model:
            def respond(self, messages, tools, *, max_output_tokens, timeout) -> ModelResponse:
                if isinstance(messages[-1], ToolResult):
                    return ModelResponse(Message("assistant", messages[-1].content))
                return ModelResponse(Message("assistant", calls=(call,)))
        with patch.object(ReadFile, "execute") as execute:
            self.assertIn("未获批准", run("read", Model(), registry))
            execute.assert_not_called()
