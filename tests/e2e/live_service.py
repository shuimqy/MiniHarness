"""使用真实 DeepSeek 和本地 App Server 验证文件读取、审批与重启后事件补读。"""

import json
import os
import runpy
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from interfaces.local import LocalClient, launch_local_server


def wait_for(client: LocalClient, run_id: str, status: str) -> dict:
    """等待指定状态，提前报告终态与超时。"""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        current = client.request("turn/status", {"run_id": run_id})
        if current["status"] == status:
            return current
        if current["terminal"]:
            raise RuntimeError(str(current))
        time.sleep(0.2)
    raise TimeoutError(f"等待任务进入 {status} 超时。")


def main():
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise SystemExit("请设置 DEEPSEEK_API_KEY。")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "sample.txt").write_text("测试样例\n样例编号 QZ-8174\n", encoding="utf-8")
        settings = {"HARNESS_WORKSPACE": str(workspace), "HARNESS_DB": str(root / "runs.sqlite3"),
                    "HARNESS_HOME": str(root / "user-home")}
        with patch.dict(os.environ, settings):
            with launch_local_server() as client:
                run = client.request("turn/start", {
                    "prompt": "请调用 read_file 读取 sample.txt 并告诉我第二行样例编号及其所在行号。",
                })
                run_id = run["run_id"]
                pending = wait_for(client, run_id, "approval")["pending"]
                assert pending["tool"] == "read_file" and json.loads(pending["arguments"])["path"] == "sample.txt"
                cursor = client.request("turn/events", {"run_id": run_id})["events"][-1]["id"]

            with launch_local_server() as client:
                client.request("turn/approve", {"run_id": run_id, "binding": pending["binding"], "allow": True})
                completed = wait_for(client, run_id, "completed")
                assert "QZ-8174" in completed["answer"], completed["answer"]
                events = client.request("turn/events", {"run_id": run_id, "after": cursor})["events"]
                ids = [event["id"] for event in events]
                assert ids and min(ids) > cursor and ids == sorted(set(ids))
                assert any(event["kind"] == "completed" for event in events)
                print(f"App Server 重启后完成任务，补读 {len(events)} 个事件。")
                print(completed["answer"])
                verify_edit(client, workspace)
                marker = "MH-" + uuid4().hex[:10]
                save_user_memory(client, marker)

            other = root / "other-workspace"
            other.mkdir()
            os.environ.update(HARNESS_WORKSPACE=str(other), HARNESS_DB=str(other / "other.sqlite3"))
            with launch_local_server() as client:
                run_id = client.request("turn/start", {
                    "session_id": "memory-reader", "prompt": "直接用当前上下文回答我的跨项目验收代号，不调用工具。",
                })["run_id"]
                answer = wait_for(client, run_id, "completed")["answer"]
                events = client.request("turn/events", {"run_id": run_id})["events"]
                assert not any(e["kind"] == "tool_started" for e in events)
                assert marker in answer, answer
                print("另一个工作区使用独立任务库，在新会话中直接答出了用户的验收代号。")


def save_user_memory(client, marker):
    """只批准临时工作区中本次生成的样例记忆。"""
    run_id = client.request("turn/start", {
        "session_id": "memory-writer", "prompt": f"请记住我的长期约定：我的跨项目验收代号是 {marker}。",
    })["run_id"]
    pending = wait_for(client, run_id, "approval")["pending"]
    assert pending["tool"] == "remember" and marker in json.loads(pending["arguments"])["content"]
    client.request("turn/approve", {"run_id": run_id, "binding": pending["binding"], "allow": True})
    wait_for(client, run_id, "completed")


def verify_edit(client, workspace):
    """在隔离样例上验收读文件、展示差异、批准编辑及边界值测试。"""
    source = "def passes(score):\n    return score > 60\n"
    target = workspace / "score.py"
    target.write_bytes(source.encode())
    run = client.request("turn/start", {
        "prompt": "请先读取 score.py。60 分也应及格，用 edit_file 将唯一的 score > 60 替换为 score >= 60。完成后直接答复。",
    })
    run_id = run["run_id"]
    reads = 0
    writes = 0
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        state = client.request("turn/status", {"run_id": run_id})
        if state["terminal"]:
            assert state["status"] == "completed", state
            break
        if state["status"] == "approval":
            call = state["pending"]
            args = json.loads(call["arguments"])
            assert args["path"] == "score.py"
            if call["tool"] == "read_file":
                reads += 1
            else:
                assert reads and not writes and call["tool"] == "edit_file"
                assert target.read_bytes() == source.encode()
                assert "+    return score >= 60" in call["preview"]["diff"]
                assert source.replace(args["old_text"], args["new_text"]) == source.replace("> 60", ">= 60")
                writes += 1
            client.request("turn/approve", {"run_id": run_id, "binding": call["binding"], "allow": True})
        time.sleep(0.1)
    else:
        raise TimeoutError("编辑任务超时。")
    assert writes == 1 and target.read_bytes() == source.replace("> 60", ">= 60").encode()
    passes = runpy.run_path(str(target))["passes"]
    assert [passes(score) for score in (59, 60, 61)] == [False, True, True]
    print("一次编辑审批后，59、60、61 分的边界验证通过。")


if __name__ == "__main__":
    main()
