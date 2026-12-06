"""验证真实本地接口、任务队列与 CLI 中断的联动。"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.persistence.store import Store
from harness.runtime.state import State
from harness.runtime.worker import execute, run_queue
from interfaces.cli.main import chat, run_turn
from interfaces.local import LocalClient, LocalServer
from service.app_server import SYSTEM_PROMPT, AppServer
from service.config import tools_for
from service.protocol import RequestError


class TestModel:
    def __init__(self):
        self.requests = []
        self.waiting = Event()
        self.release = Event()

    def respond(self, messages, tools, **options):
        self.requests.append(messages)
        latest = messages[-1]
        if isinstance(latest, ToolResult):
            reply = Message("assistant", latest.content)
        elif latest.text == "读取":
            call = ToolCall("read", "read_file", '{"path":"sample.txt"}')
            reply = Message("assistant", calls=(call,))
        else:
            if latest.text == "中断":
                self.waiting.set()
                if not self.release.wait(5):
                    raise TimeoutError("测试未释放模型请求")
            reply = Message("assistant", "完成")
        return ModelResponse(reply, total_tokens=20)


class RestoringModel(TestModel):
    def respond(self, messages, tools, **options):
        self.requests.append(messages)
        latest = messages[-1]
        if isinstance(latest, ToolResult):
            call_name = messages[-2].calls[0].name
            if call_name == "list_interrupted_tasks":
                task = json.loads(latest.content)[0]
                call = ToolCall("resume", "resume_task", json.dumps({"run_id": task["run_id"]}))
                reply = Message("assistant", calls=(call,))
            elif not self.waiting.is_set():
                self.waiting.set()
                if not self.release.wait(10):
                    raise TimeoutError("测试未释放模型请求")
                reply = Message("assistant", "这条迟到的回复应被丢弃")
            else:
                reply = Message("assistant", f"检查完成，文件结果为 {latest.content}")
        elif latest.text == "检查样例":
            reply = Message("assistant", calls=(ToolCall("read", "read_file", '{"path":"sample.txt"}'),))
        elif latest.text == "把上回的检查做完":
            if "list_interrupted_tasks" not in {tool.name for tool in tools}:
                raise AssertionError("恢复工具未提供给模型")
            reply = Message("assistant", calls=(ToolCall("list", "list_interrupted_tasks", "{}"),))
        else:
            reply = Message("assistant", "普通答复")
        return ModelResponse(reply, total_tokens=20)


class LocalInterfaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / "test.sqlite3")
        app = AppServer(self.store)
        self.server = LocalServer(app, "local-test")
        self.addCleanup(self.server.server_close)
        server_thread = Thread(target=self.server.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(server_thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.client = LocalClient(self.port, "local-test")
        self.model = TestModel()
        stop = Event()
        registry = tools_for(self.root, approve_reads=True)
        worker = Thread(target=run_queue, args=(self.store, lambda _: self.model, registry, stop),
                        kwargs={"prepare_tools": app.tools_for_run}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(stop.set)
        self.addCleanup(self.model.release.set)

    def test_picker_switches_conversation_without_submitting_command(self):
        options = {"session_id": "新会话"}
        self.assertEqual(self.client.request("session/list", {})["sessions"], [])
        run_turn(self.client, "原话题", {"session_id": "旧会话"}, interactive=False)
        other = Store(self.store.path, workspace=self.root / "另一个项目")
        other.submit("其他项目的话题", session_id="其他会话")
        listed = self.client.request("session/list", {})["sessions"]
        self.assertEqual([s["title"] for s in listed], ["原话题"])
        with self.assertRaises(RequestError):
            self.client.request("session/open", {"session_id": "其他会话"})
        with patch("builtins.input", side_effect=["/resume", "", "/resume", "1", "接着聊", "/exit"]), patch("builtins.print") as out:
            chat(self.client, options)
        out.assert_any_call("你> 原话题")
        self.assertEqual(options["session_id"], "旧会话")
        self.assertEqual([m.text for m in self.model.requests[-1] if getattr(m, "role", "") == "user"],
                         ["原话题", "接着聊"])

    def test_local_file_approval_and_history(self):
        (self.root / "sample.txt").write_text("QZ-8174", encoding="utf-8")
        options = {"session_id": "terminal"}
        with patch("builtins.input", return_value="y") as prompt, patch("builtins.print") as output:
            answer = run_turn(self.client, "读取", options, interactive=True)
        self.assertIn("QZ-8174", answer)
        self.assertIn("sample.txt", prompt.call_args.args[0])
        output.assert_any_call("正在调用工具：read_file", flush=True)

        other_client = LocalClient(self.port, "local-test")
        self.assertEqual(run_turn(other_client, "继续", options, interactive=False), "完成")
        history = self.model.requests[-1]
        self.assertEqual(history[0], Message("system", SYSTEM_PROMPT))
        self.assertTrue(any(isinstance(item, ToolResult) and item.tool_call_id == "read" for item in history))
        self.assertEqual([item.text for item in history if isinstance(item, Message) and item.role == "user"],
                         ["读取", "继续"])

    def test_interrupt_reaches_worker_and_keeps_session_usable(self):
        options = {"session_id": "terminal"}
        self.assertEqual(run_turn(self.client, "准备", options, interactive=False), "完成")
        ids = []

        def interrupt(client, run_id, interactive):
            self.assertTrue(self.model.waiting.wait(5))
            ids.append(run_id)
            other_client = LocalClient(self.port, "local-test")
            with self.assertRaises(RequestError) as conflict:
                other_client.request("turn/start", {"prompt": "并发任务", **options})
            self.assertEqual(conflict.exception.code, "conflict")
            raise KeyboardInterrupt

        with patch("interfaces.cli.main._follow", side_effect=interrupt):
            self.assertEqual(run_turn(self.client, "中断", options, interactive=True), "本轮已中断，进度已保存。")
        status = self.client.request("turn/status", {"run_id": ids[0]})
        self.assertEqual(status["status"], "interrupted")
        self.model.release.set()
        self.assertEqual(run_turn(self.client, "继续", options, interactive=False), "完成")
        self.assertEqual(self.model.requests[-1],
                         (Message("system", SYSTEM_PROMPT), Message("user", "准备"),
                          Message("assistant", "完成"), Message("user", "继续")))
        events = self.client.request("turn/events", {"run_id": ids[0], "after": 0})["events"]
        self.assertEqual(events[-1]["kind"], "interrupted")

    def test_model_can_resume_from_saved_tool_result_after_an_ordinary_message(self):
        self.model = RestoringModel()
        self.addCleanup(self.model.release.set)
        (self.root / "sample.txt").write_text("QZ-8174", encoding="utf-8")
        options = {"session_id": "terminal"}
        run_id = self.client.request("turn/start", {"prompt": "检查样例", **options})["run_id"]
        for _ in range(100):
            status = self.client.request("turn/status", {"run_id": run_id})
            if status["status"] == "approval":
                break
            time.sleep(0.02)
        self.assertEqual(status["status"], "approval")
        self.client.request("turn/approve", {"run_id": run_id, "binding": status["pending"]["binding"], "allow": True})
        self.assertTrue(self.model.waiting.wait(5))
        self.assertEqual(self.client.request("turn/interrupt", {"run_id": run_id})["status"], "interrupted")
        self.model.release.set()

        self.assertEqual(run_turn(self.client, "问个别的问题", options, interactive=False), "普通答复")
        self.assertEqual(self.client.request("turn/status", {"run_id": run_id})["status"], "interrupted")
        with patch("builtins.print") as output:
            self.assertIn("QZ-8174", run_turn(self.client, "把上回的检查做完", options, interactive=True))
        output.assert_any_call(f"正在继续任务 {run_id}。", flush=True)
        self.assertEqual(self.client.request("turn/status", {"run_id": run_id})["status"], "completed")
        events = self.client.request("turn/events", {"run_id": run_id, "after": 0})["events"]
        self.assertEqual([event["details"]["tool"] for event in events if event["kind"] == "tool_started"],
                         ["read_file"])
        self.assertIn("resumed", [event["kind"] for event in events])
        self.assertIn(Message("user", "问个别的问题"), self.model.requests[-1])
        self.assertEqual(run_turn(self.client, "回顾", options, interactive=False), "普通答复")
        self.assertTrue(any(isinstance(message, ToolResult) for message in self.model.requests[-1]))

    def test_local_protocol_checks_credentials(self):
        unauthenticated = LocalClient(self.port, "wrong-token")
        with self.assertRaises(RequestError) as error:
            unauthenticated.request("turn/status", {"run_id": "missing"})
        self.assertEqual(error.exception.code, "unauthorized")

    def test_pending_tool_stays_pending_if_worker_observes_interrupt_before_call(self):
        store = Store(self.root / "effects.sqlite3")
        run_id = store.submit("执行操作", session_id="terminal")
        self.assertEqual(store.claim(), run_id)
        row = store.snapshot(run_id)
        state = State.load(row["checkpoint"])
        call = ToolCall("effect", "write", "{}")
        state.messages.append(Message("assistant", calls=(call,)))
        state.pending = [call]
        state.phase = "invoking"
        state.invocation_replay_safe = False
        store.save(row, state, "running", "tool_started")
        store.interrupt(run_id)

        registry = Mock()
        execute(store, run_id, Mock(), registry)
        registry.execute.assert_not_called()
        paused = store.snapshot(run_id)
        self.assertEqual(paused["status"], "interrupted")
        checkpoint = State.load(paused["checkpoint"])
        self.assertEqual(checkpoint.phase, "tool")
        self.assertEqual(checkpoint.pending, [call])
