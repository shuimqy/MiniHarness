"""使用真实 DeepSeek、本地 API 和独立 Worker 对公开样例文件执行一次端到端验收。"""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import httpx


def main():
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise SystemExit("请设置 DEEPSEEK_API_KEY。")
    with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
        root = Path(temporary)
        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "sample.txt").write_text("测试样例\n样例编号 QZ-8174\n", encoding="utf-8")
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            port = port_probe.getsockname()[1]
        token = secrets.token_hex(24)
        env = dict(os.environ, HARNESS_API_TOKEN=token, HARNESS_DB=str(root/"runs.sqlite3"),
                   HARNESS_WORKSPACE=str(workspace), HARNESS_PORT=str(port), PYTHONIOENCODING="utf-8")
        # 直接启动解释器以便测量服务进程，避免包含命令包装器的内存。
        env["PYTHONPATH"] = os.pathsep.join(sys.path)
        def launch(module, key):
            child_env = env.copy()
            child_env.pop(key, None)
            process = subprocess.Popen([sys._base_executable, "-c", f"from {module} import main; main()"],
                                       env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def stop():
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
            stack.callback(stop)
            return process

        api = launch("interfaces.api.app", "DEEPSEEK_API_KEY")
        worker = launch("worker.main", "HARNESS_API_TOKEN")
        base = f"http://127.0.0.1:{port}"
        headers = {"Authorization": "Bearer " + token}
        with httpx.Client(base_url=base, headers=headers, trust_env=False, timeout=10) as client:
            for _ in range(100):
                try:
                    if client.get("/runs/not-found").status_code == 404:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(.1)
            started = time.monotonic()
            submit = client.post("/runs", json={"prompt":"请调用 read_file 读取 sample.txt 并告诉我第二行样例编号及其所在行号。"})
            submit.raise_for_status()
            route = "/runs/" + submit.json()["run_id"]
            with client.stream("GET", route+"/events") as stream:
                cursor = next(int(line[4:]) for line in stream.iter_lines() if line.startswith("id: "))
        # 首个订阅连接和客户端均已关闭，使用新连接查看后台任务。
        with httpx.Client(base_url=base, headers=headers, trust_env=False) as client:
            def wait_for(status):
                for _ in range(400):
                    current = client.get(route).raise_for_status().json()
                    if current["status"] == status:
                        return current
                    if current["status"] in ("failed", "cancelled", "expired"):
                        raise RuntimeError(str(current))
                    time.sleep(.2)
                raise RuntimeError("任务等待超时")
            pending = wait_for("approval")["pending"]
            assert pending["tool"] == "read_file" and json.loads(pending["arguments"])["path"] == "sample.txt"
            worker.terminate()
            worker.wait(timeout=10)
            worker = launch("worker.main", "HARNESS_API_TOKEN")
            client.post(route+"/approve", json={"binding":pending["binding"], "allow":True}).raise_for_status()
            completed = wait_for("completed")
            assert "QZ-8174" in completed["answer"], completed["answer"]
            replay = client.get(route+"/events", headers={"Last-Event-ID":str(cursor)}).raise_for_status().text
            ids = [int(line[4:]) for line in replay.splitlines() if line.startswith("id: ")]
            assert ids and min(ids) > cursor and ids == sorted(set(ids)) and "event: completed" in replay
            print(f"断线与重启后完成，SSE 补发 {len(ids)} 个事件；耗时 {time.monotonic()-started:.2f} 秒；"
                  f"供应商报告 {completed['reported_tokens']} tokens。")
            print(completed["answer"])
            if os.name == "nt":
                for name, process in [("API", api), ("Worker", worker)]:
                    raw = subprocess.check_output(["powershell", "-NoProfile", "-Command",
                                                   f"(Get-Process -Id {process.pid}).PeakWorkingSet64"])
                    print(f"{name} 峰值工作集 {int(raw)/1048576:.1f} MiB")


if __name__ == "__main__":
    main()
