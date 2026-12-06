"""验证用户记忆跨工作区共享、旧数据导入以及读写权限。"""

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from harness.core.protocols import ToolCall
from harness.context.messages import with_user_memory
from harness.memory.user import UserMemory
from harness.memory.legacy import workspace_document
from harness.security.policy import PermissionMode
from harness.persistence.store import Store
from harness.runtime.state import State
from service.app_server import AppServer
from service.config import tools_for, user_memory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "user-home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, HARNESS_HOME=str(self.home)))
        self.memory = user_memory()

    def test_persistence_update_and_literal_search(self):
        self.assertEqual(self.memory.search("", 5), [])
        self.assertFalse(self.memory.path.exists())
        self.memory.save("依赖管理", "使用 pip")
        self.memory.save("依赖管理", "使用 uv")
        self.memory.save("覆盖率", "目标 90%")
        reopened = user_memory()
        self.assertEqual(reopened.search("依赖 UV", 5), [{"topic": "依赖管理", "content": "使用 uv"}])
        self.assertEqual(reopened.search("pip", 5), [])
        self.assertEqual(reopened.search("%", 5), reopened.search("", 1))
        other = self.root / "另一个项目"
        other.mkdir()
        (other / "MEMORY.md").write_text("无关工作区文档", encoding="utf-8")
        registry = tools_for(other)
        read = ToolCall("search", "search_memory", '{"query":"uv"}')
        self.assertEqual(json.loads(registry.execute(read).content), reopened.search("uv", 5))
        forget = ToolCall("forget", "forget_memory", json.dumps({"topic": "依赖管理", "content": "使用 uv"}))
        self.assertTrue(registry.execute(forget, approved=True).success)
        self.assertEqual(self.memory.search("uv", 5), [])
        self.assertNotIn("无关工作区文档", self.memory.document())

    def test_concurrent_updates_leave_one_complete_value(self):
        values = ["约定 A", "约定 B"]
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda value: self.memory.save("约定", value), values))
        items = self.memory.search("", 5)
        self.assertEqual(len(items), 1)
        self.assertIn(items[0]["content"], values)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda topic: self.memory.save(topic, "另一个值"), ["独立 A", "独立 B"]))
        self.assertEqual(len(self.memory.search("", 5)), 3)

    def test_legacy_migration_merges_once_and_respects_read_only(self):
        old = self.root / ".miniharness" / "memory.sqlite3"
        old.parent.mkdir()
        db = sqlite3.connect(old)
        with db:
            db.execute("CREATE TABLE memories(topic TEXT, content TEXT, updated_ns INTEGER)")
            db.executemany("INSERT INTO memories VALUES(?,?,?)", [("依赖", "pip", 1), ("规范", "遵守约定", 2)])
        db.close()
        original = "# 项目记忆\n\n## 依赖\n\nuv\n"
        source = self.root / "MEMORY.md"
        source.write_text(original, encoding="utf-8")
        reader = user_memory(read_only=True)
        legacy = workspace_document(self.root)
        self.assertEqual(reader.document(), "")
        with self.assertRaises(ValueError):
            reader.import_document("旧项目", legacy)
        self.assertTrue(self.memory.import_document("旧项目", legacy))
        self.assertFalse(self.memory.import_document("旧项目", legacy))
        self.assertEqual(source.read_text(encoding="utf-8"), original)
        self.assertEqual(self.memory.search("依赖", 5)[0]["content"], "uv")
        self.assertIn("遵守约定", self.memory.path.read_text(encoding="utf-8"))
        self.assertTrue(self.memory.forget("规范", "遵守约定"))
        self.memory.path.unlink()
        self.assertEqual(user_memory().document(), "")
        self.assertTrue(old.exists())

    def test_multiline_content_and_handwritten_text(self):
        original = "# 团队说明\n\n手写前言\n\n## 代码\n\n~~~md\n## 示例标题\n~~~\n"
        self.memory.path.write_text(original, encoding="utf-8")
        self.memory.save("主题\n两行", "第一行\n\n## 嵌套标题\n> 引用")
        self.assertEqual(self.memory.search("两行", 5)[0]["content"], "第一行\n\n## 嵌套标题\n> 引用")
        self.assertEqual(len(self.memory.search("", 5)), 2)
        self.memory.forget("主题\n两行", "第一行\n\n## 嵌套标题\n> 引用")
        self.assertEqual(self.memory.path.read_text(encoding="utf-8"), original)

    def test_new_turn_reads_current_markdown_even_without_tool_calls(self):
        store = Store(self.root / "runs.sqlite3")
        server = AppServer(store, read_memory=self.memory.document)
        for session, text in [("first", "使用 uv"), ("second", "使用新版约定")]:
            self.memory.path.write_text(text, encoding="utf-8")
            run = server.request("turn/start", {"session_id": session, "prompt": "开始"})
            state = State.load(store.snapshot(run["run_id"])["checkpoint"])
            self.assertIn(text, state.messages[0].text)
            self.assertEqual([message.role for message in state.messages], ["system", "user"])
        excerpt = with_user_memory("系统", "约" * 10000, 1024)
        self.assertIn("节选", excerpt)
        self.assertLess(len(excerpt.encode()), 512)

    def test_project_scope_and_permission_are_server_owned(self):
        registry = tools_for(self.root)
        write = ToolCall("1", "remember", json.dumps({"topic": "依赖", "content": "用 uv"}))
        self.assertFalse(registry.execute(write).success)
        self.assertFalse(self.memory.path.exists())
        self.assertTrue(registry.execute(write, approved=True).success)
        read_only = tools_for(self.root, mode=PermissionMode.READ_ONLY)
        self.assertFalse(read_only.execute(write, approved=True).success)
        read = ToolCall("2", "search_memory", '{"query":"uv"}')
        self.assertEqual(json.loads(read_only.execute(read).content), [{"topic": "依赖", "content": "用 uv"}])
        for args in ('{"workspace":"elsewhere"}', '{"limit":0}', '{"limit":11}'):
            self.assertFalse(registry.execute(ToolCall("3", "search_memory", args)).success)

    def test_forget_requires_approval_and_matches_one_current_record(self):
        self.assertFalse(self.memory.forget("依赖", "用 uv"))
        self.assertFalse(self.memory.path.exists())
        self.memory.save("依赖", "用 uv")
        self.memory.save("其他约定", "用 uv")
        registry = tools_for(self.root)
        call = ToolCall("1", "forget_memory", json.dumps({"topic": "依赖", "content": "用 uv"}))
        self.assertFalse(registry.execute(call).success)
        readonly = tools_for(self.root, mode=PermissionMode.READ_ONLY)
        self.assertFalse(readonly.execute(call, approved=True).success)
        self.assertEqual(len(self.memory.search("用 uv", 5)), 2)
        self.memory.save("依赖", "用 pip")
        self.assertIn("未移除", registry.execute(call, approved=True).content)
        self.assertEqual(self.memory.search("依赖", 1)[0]["content"], "用 pip")
        current = ToolCall("2", "forget_memory", json.dumps({"topic": "依赖", "content": "用 pip"}))
        self.assertIn("已移除", registry.execute(current, approved=True).content)
        self.assertEqual(user_memory().search("", 5), [{"topic": "其他约定", "content": "用 uv"}])
