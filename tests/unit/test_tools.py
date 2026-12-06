import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.core.protocols import ToolCall
from harness.tools.filesystem.list_files import ListFiles
from harness.tools.registry import ToolRegistry


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "项目"
        self.root.mkdir()
        (self.root / "文档").mkdir()
        (self.root / "文件.txt").touch()
        self.registry = ToolRegistry([ListFiles(self.root)])

    def query(self, **kwargs):
        return self.registry.execute(ToolCall("query", "list_files", json.dumps(kwargs)))

    def test_default_and_subdirectory(self):
        result = self.query()
        self.assertTrue(result.success)
        self.assertEqual(json.loads(result.content), [
            {"名称": "文件.txt", "类型": "文件"}, {"名称": "文档", "类型": "目录"},
        ])
        self.assertEqual(self.query(path="文档").content, "[]")

    def test_invalid_paths(self):
        for path in ("..", "../项目外", str(self.root), "文件.txt", "不存在"):
            with self.subTest(path=path):
                self.assertFalse(self.query(path=path).success)

    def test_outside_link(self):
        external = self.root.parent / "外部"
        external.mkdir()
        link = self.root / "链接"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(external), str(link))
        else:
            link.symlink_to(external, target_is_directory=True)
        self.assertFalse(self.query(path=link.name).success)

    def test_duplicate_tool_names(self):
        with self.assertRaisesRegex(ValueError, "工具名称不能重复"):
            ToolRegistry([ListFiles(self.root), ListFiles(self.root)])
