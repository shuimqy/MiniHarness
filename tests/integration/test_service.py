import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from harness.core.protocols import Message, ModelResponse, ToolCall, ToolResult
from harness.persistence.errors import Conflict
from harness.persistence.store import Store
from harness.runtime.state import State
from harness.runtime.worker import execute, worker_lock
from harness.tools.math.add import Add
from harness.tools.registry import ToolRegistry

try:
    from fastapi.testclient import TestClient
    from interfaces.api.app import create_app
except ModuleNotFoundError as exc:
    if exc.name not in {"fastapi", "uvicorn"}:
        raise
    TestClient = None


class Count(Add):
    operation = "write"
    replay_safe = False
    name = "count"

    def __init__(self, root):
        self.record = Path(root) / "calls.txt"

    def execute(self, values):
        with self.record.open("a") as f:
            f.write("called\n")
        return super().execute(values)


class Model:
    def respond(self, messages, tools, *, max_output_tokens, timeout) -> ModelResponse:
        if isinstance(messages[-1], ToolResult):
            return ModelResponse(Message("assistant", messages[-1].content), total_tokens=7)
        call = ToolCall("example", "count", '{"a":2,"b":3}')
        return ModelResponse(Message("assistant", calls=(call,)), total_tokens=7)


def process_task(path, crash_at):
    store = Store(path)
    registry = ToolRegistry([Count(Path(path).parent)])
    save = store.save
    def commit(row, state, status, event, error=""):
        if crash_at == "after_effect_cancel" and event == "tool_completed":
            store.cancel(run_id)
            os._exit(27)
        if crash_at == "after_effect" and event == "tool_completed":
            os._exit(27)
        save(row, state, status, event, error)
        if event == crash_at:
            os._exit(27)
    with worker_lock(path):
        store.recover(registry)
        run_id = store.claim()
        if run_id:
            with patch.object(store, "save", commit):
                execute(store, run_id, Model(), registry)


@unittest.skipIf(TestClient is None, "Web 接入测试需要安装 web 可选依赖")
class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "runs.db"
        self.store = Store(self.path)
        self.enterContext(patch.dict(os.environ, HARNESS_HOME=str(Path(temp.name) / "user-home")))
        self.client = TestClient(create_app(self.store, "local-test"), headers={"Authorization":"Bearer local-test"})
        self.addCleanup(self.client.close)

    def worker(self, crash_at="", expected=0):
        process = subprocess.run([sys.executable, __file__, str(self.path), crash_at], timeout=15, capture_output=True)
        self.assertEqual(process.returncode, expected, process.stderr.decode(errors="replace"))

    def submit(self):
        response = self.client.post("/runs", json={"prompt":"测试"})
        self.assertEqual(response.status_code, 202, response.text)
        return "/runs/" + response.json()["run_id"]

    def test_recovery_and_sse_replay(self):
        route = self.submit()
        self.worker("model_replied", 27)
        self.worker("approval_requested", 27)
        self.worker()
        pending = self.client.get(route).json()["pending"]
        body = {"binding":pending["binding"], "allow":True}
        self.assertEqual(self.client.post(route+"/approve", json={**body, "binding":"x"*64}).status_code, 409)
        self.assertEqual(self.client.post(route+"/approve", json=body).status_code, 200)
        self.assertEqual(self.client.post(route+"/approve", json=body).status_code, 409)
        self.worker("after_effect", 27)
        self.worker()
        status = self.client.get(route).json()
        self.assertEqual(status["status"], "uncertain")
        self.assertEqual(status["pending"], pending)
        resolution = {"binding":pending["binding"], "success":True, "result":"5"}
        self.assertEqual(self.client.post(route+"/resume", json=resolution).status_code, 200)
        self.assertEqual(self.client.post(route+"/resume", json=resolution).status_code, 409)
        self.worker()
        completed = self.client.get(route).json()
        self.assertEqual(completed["answer"], "5")
        self.assertEqual(completed["reported_tokens"], 14)
        self.assertEqual(completed["charged_tokens"], 14)
        self.assertEqual((self.path.parent/"calls.txt").read_text().splitlines(), ["called"])
        events = self.client.get(route+"/events").text
        ids = [int(line[4:]) for line in events.splitlines() if line.startswith("id: ")]
        self.assertEqual(ids, sorted(set(ids)))
        replay = self.client.get(route+"/events", headers={"Last-Event-ID": str(ids[-2])}).text
        self.assertIn(f"id: {ids[-1]}\n", replay)
        self.assertNotIn(f"id: {ids[-2]}\n", replay)
        self.assertNotIn("example", events)

    def test_concurrent_claim_cancel_and_auth(self):
        route = self.submit()
        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(lambda _: self.store.claim(), range(2)))
        self.assertEqual(claims.count(None), 1)
        self.assertEqual(self.client.get(route, headers={"Authorization": ""}).status_code, 401)
        self.assertEqual(self.client.get("/runs/missing").status_code, 404)
        run_id = route.split("/")[-1]
        initial = self.store.snapshot(run_id)
        self.client.post(route+"/cancel")
        with self.assertRaises(Conflict):
            self.store.save(initial, State.load(initial["checkpoint"]), "running", "late")
        self.assertEqual(self.client.get(route).json()["status"], "cancelled")

    def test_cancel_preserves_uncertain_effect_until_verified(self):
        route = self.submit()
        self.worker()
        pending = self.client.get(route).json()["pending"]
        binding = pending["binding"]
        self.client.post(route+"/approve", json={"binding": binding, "allow": True}).raise_for_status()
        self.worker("after_effect_cancel", 27)
        self.worker()
        status = self.client.get(route).json()
        self.assertEqual(status["status"], "uncertain")
        self.assertTrue(status["cancel_requested"])
        response = self.client.post(route+"/resume", json={"binding": binding, "success": True, "result": "5"})
        self.assertEqual(response.raise_for_status().json()["status"], "cancelled")
        self.assertEqual((self.path.parent/"calls.txt").read_text().splitlines(), ["called"])

    def test_different_parameters_invalidate_approval(self):
        from harness.runtime.engine import advance
        registry = ToolRegistry([Count(self.path.parent)])
        state = State.start("test")
        for _ in range(3):
            advance(state, Model(), registry)
        state.approved = state.binding()
        state.phase = "tool"
        state.pending[0] = ToolCall("example", "count", '{"a":7,"b":3}')
        self.assertEqual(advance(state, Model(), registry), "approval_requested")
        self.assertFalse((self.path.parent/"calls.txt").exists())


if __name__ == "__main__" and len(sys.argv) == 3:
    process_task(sys.argv[1], sys.argv[2])
