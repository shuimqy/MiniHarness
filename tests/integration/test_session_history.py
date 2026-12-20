"""验证会话历史的迁移、事务回滚与进程重启后的续聊。"""

import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.persistence.store import Store
from harness.runtime.state import State
from harness.runtime.worker import run_queue
from harness.tools.math.add import Add
from harness.tools.registry import ToolRegistry
from service.app_server import AppServer
from service.protocol import RequestError


class SessionHistoryTests(unittest.TestCase):
    def test_canvas_branches_keep_ancestors_during_execution_and_resume(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "runs.db", workspace=root)
            app = AppServer(store)

            def start(prompt, parent):
                return app.request("turn/start", {"session_id": "board", "prompt": prompt,
                                                  "parent_run_id": parent})["run_id"]

            def finish(run, expected):
                self.assertEqual(store.claim(), run)
                row, state = store.execution_state(run)
                self.assertEqual([m.text for m in state.messages if m.role == "user"], expected)
                state.answer = "答复" + expected[-1]
                state.messages.append(Message("assistant", state.answer))
                store.save(row, state, "completed", "completed")

            first = start("总结", "")
            finish(first, ["总结"])
            left = start("算法", first)
            finish(left, ["总结", "算法"])
            right = start("实验", first)
            store.interrupt(right)
            finish(start("代码", left), ["总结", "算法", "代码"])
            app.request("turn/continue", {"run_id": right})
            finish(right, ["总结", "实验"])
            finish(start("复现", right), ["总结", "实验", "复现"])
            finish(start("独立任务", ""), ["独立任务"])
            with self.assertRaises(RequestError):
                app.request("turn/start", {"session_id": "another", "prompt": "跨画布", "parent_run_id": first})

    def test_desktop_resume_and_turn_pages(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "runs.db"
            store = Store(db, workspace=root)
            app = AppServer(store)
            session = {"session_id": "desktop"}
            first = app.request("turn/start", {**session, "prompt": "计算"})["run_id"]
            store.interrupt_active()
            other = AppServer(Store(db, workspace=Path(root) / "other"))
            self.assertEqual(other.request("session/turns", session)["turns"], [])
            with self.assertRaises(RequestError):
                other.request("turn/continue", {"run_id": first})
            for i in range(20):
                app.request("turn/start", {**session, "prompt": str(i)})
                with self.assertRaises(RequestError):
                    app.request("turn/continue", {"run_id": first})
                store.interrupt_active()

            app.request("turn/continue", {"run_id": first})
            self.assertEqual(store.claim(), first)
            row, state = store.execution_state(first)
            state.messages.extend([Message("assistant", calls=(ToolCall("c", "add", "{}"),)),
                                   ToolResult("c", "5", True), Message("assistant", "五")])
            state.answer = "五"
            store.save(row, state, "completed", "completed")
            page = app.request("session/turns", session)
            self.assertEqual(len(page["turns"]), 20)
            latest = page["turns"][0]
            self.assertEqual(latest["run_id"], first)
            self.assertEqual(latest["messages"][0]["role"], "user")
            self.assertEqual(latest["messages"][2]["content"], "5")
            older = app.request("session/turns", {**session, "before": page["before"]})
            self.assertEqual(len(older["turns"]), 1)
            self.assertIsNone(older["before"])
            self.assertEqual(older["turns"][0]["messages"][0]["text"], "0")

    def test_migrate_then_retry_completed_turn(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "runs.db")
            session = "../旧会话"
            first = store.submit("计算", session_id=session, system_prompt="旧指令")
            row = store.snapshot(first)
            state = State.load(row["checkpoint"])
            state.messages.extend([Message("assistant", calls=(ToolCall("a", "add", "{}"),)),
                                   ToolResult("a", "3", True), Message("assistant", "结果是 3")])
            # 模拟升级前已完成的任务，只有完整检查点。
            with store.connection(True) as db:
                db.execute("UPDATE runs SET status='completed',history_end=NULL,checkpoint=? WHERE id=?", (state.dump(), first))
            second = store.submit("继续", session_id=session, system_prompt="新指令")
            with store.connection() as db:
                raw = store.row(db, second)
                base = raw["history_end"]
                self.assertGreater(base, 0)
                compact = State.load(raw["checkpoint"])
                self.assertEqual(compact.messages, [Message("system", "新指令"), Message("user", "继续")])
            row = store.snapshot(second)
            state = State.load(row["checkpoint"])
            self.assertEqual(state.messages[0].text, "新指令")
            self.assertEqual(state.messages[3], ToolResult("a", "3", True))
            state.messages.append(Message("assistant", "好"))
            state.answer = "好"
            with self.assertRaises(RuntimeError), store.connection(True) as db:
                store.update(db, row, state, "completed", "completed")
                raise RuntimeError("模拟文件已写入，数据库未提交")
            with store.connection() as db:
                self.assertIsNotNone(store.row(db, second)["checkpoint"])
                self.assertEqual(store._history_end(db, session), base)
            store.save(row, state, "completed", "completed")
            path, = store.history.directory.glob("*.jsonl")
            records = [json.loads(line) for line in path.read_text("utf8").splitlines()]
            self.assertEqual([r["run_id"] for r in records], [first, second])
            self.assertEqual(len(records[1]["messages"]), 2)
            store = Store(store.path)
            # 已完成的旧任务也仍按自己的游标还原，不读入后来追加的消息。
            self.assertIsNone(store.snapshot(second)["checkpoint"])
            self.assertEqual(store.public(second)["answer"], "好")
            third = store.submit("下一轮", session_id=session)
            loaded = State.load(store.snapshot(third)["checkpoint"])
            self.assertEqual(loaded.messages[:-1], state.messages)

    def test_worker_reads_history_once_while_advancing_multiple_steps(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "runs.db")
            registry = ToolRegistry([Add()])
            model = Mock()
            model.respond.side_effect = [
                ModelResponse(Message("assistant", "上一轮答案"), 10),
                ModelResponse(Message("assistant", calls=(ToolCall("sum", "add", '{"a":2,"b":3}'),)), 10),
                ModelResponse(Message("assistant", "结果是 5"), 10),
            ]
            store.submit("第一轮", session_id="计算")
            run_queue(store, lambda _: model, registry, Event(), once=True)
            run_id = store.submit("再做一次加法", session_id="计算")
            with patch.object(store.history, "read", wraps=store.history.read) as read:
                run_queue(store, lambda _: model, registry, Event(), once=True)
                read.assert_called_once()
            self.assertEqual(store.public(run_id)["answer"], "结果是 5")
            messages = model.respond.call_args.args[0]
            self.assertIn(Message("assistant", "上一轮答案"), messages)
            self.assertEqual(messages[-1], ToolResult("sum", "5", True))

    def test_completed_run_keeps_summary_and_uses_its_own_archived_history(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "runs.db")
            session = "工具会话"
            prompt = "请阅读文件" * 40
            run_id = store.submit(prompt, session_id=session, system_prompt="本轮指令")
            row = store.snapshot(run_id)
            state = State.load(row["checkpoint"])
            content = "文件中的一段正文" * 5000
            state.messages.extend([Message("assistant", calls=(ToolCall("file", "read_file", "{}"),)),
                                   ToolResult("file", content, True), Message("assistant", "已读完")])
            state.phase = "completed"
            state.answer = "已读完"
            store.save(row, state, "completed", "completed")
            with store.connection() as db:
                summary = store.row(db, run_id)
                self.assertIsNone(summary["checkpoint"])
                self.assertEqual(summary["completed_start"], 0)
                self.assertGreater(summary["completed_end"], 0)
            # 状态只读取该轮的归档记录；会话列表直接使用数据库中的标题。
            with patch.object(store.history, "read", side_effect=AssertionError("不应读取历史")):
                self.assertEqual(store.public(run_id)["answer"], "已读完")
                self.assertEqual(store.list_sessions(0)["sessions"][0]["title"], prompt[:80])
            later = store.submit("下一轮", session_id=session, system_prompt="新指令")
            row = store.snapshot(later)
            next_state = State.load(row["checkpoint"])
            next_state.messages.append(Message("assistant", "新的答案"))
            next_state.answer = "新的答案"
            next_state.phase = "completed"
            store.save(row, next_state, "completed", "completed")
            reopened = Store(store.path)
            self.assertIsNone(reopened.snapshot(run_id)["checkpoint"])
            self.assertEqual(reopened.public(run_id)["answer"], "已读完")
            self.assertEqual(reopened.session_preview(session)["messages"][-1]["text"], "新的答案")

    def test_upgrade_releases_verified_archives_and_preserves_active_checkpoint(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "runs.db")
            done = store.submit("第一轮", session_id="旧会话")
            row = store.snapshot(done)
            state = State.load(row["checkpoint"])
            state.messages.append(Message("assistant", "旧答复"))
            state.phase, state.answer, state.steps = "completed", "旧答复", 2
            store.save(row, state, "completed", "completed")
            active = store.submit("第二轮", session_id="旧会话")
            store.interrupt(active)
            # 还原上版的非空列和完成检查点，模拟已有数据库升级。
            with store.connection(True) as db:
                db.execute("ALTER TABLE runs DROP COLUMN completed_start")
                db.execute("ALTER TABLE runs RENAME COLUMN checkpoint TO original")
                db.execute("ALTER TABLE runs ADD COLUMN checkpoint TEXT NOT NULL DEFAULT ''")
                db.execute("UPDATE runs SET checkpoint=coalesce(original,?)", (state.dump(),))
                db.execute("ALTER TABLE runs DROP COLUMN original")
            updated = Store(store.path)
            self.assertIsNone(updated.snapshot(done)["checkpoint"])
            self.assertEqual(updated.public(done)["answer"], "旧答复")
            self.assertEqual(updated.public(done)["steps"], 2)
            self.assertIsNotNone(updated.snapshot(active)["checkpoint"])
            self.assertEqual(updated.status(active), "interrupted")
