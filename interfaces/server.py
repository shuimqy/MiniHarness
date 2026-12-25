"""本地 App Server 入口，并在同一进程启动任务执行线程。"""

import argparse
import os
import sys
from pathlib import Path
from threading import Event, Thread

from openai import OpenAI

from harness.models.deepseek import DeepSeek
from harness.runtime.worker import run_queue, worker_lock
from harness.security.policy import PermissionMode
from interfaces.local import TOKEN_ENV, LocalServer
from service.app_server import AppServer
from service.config import recover_sandbox, store_from_env, tools_for, user_memory


def _watch_parent(server):
    """托管模式下，父进程关闭管道即结束本地服务。"""
    sys.stdin.buffer.read()
    server.shutdown()


def main():
    """独立模式可由多个客户端共享，托管模式由 CLI 启动和关闭。"""
    parser = argparse.ArgumentParser(description="运行本地 MiniHarness App Server")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pause-on-exit", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    key = os.getenv("DEEPSEEK_API_KEY")
    token = os.getenv(TOKEN_ENV)
    if not key or not token:
        parser.error(f"请设置 DEEPSEEK_API_KEY 和 {TOKEN_ENV}。")
    store = store_from_env()
    root = Path(os.getenv("HARNESS_WORKSPACE", "."))
    try:
        mode = PermissionMode(os.getenv("HARNESS_PERMISSION_MODE", "default"))
    except ValueError:
        parser.error("HARNESS_PERMISSION_MODE 必须为 default 或 read-only。")
    memory = user_memory(read_only=mode == PermissionMode.READ_ONLY)
    registry = tools_for(root, approve_reads=True, mode=mode, memory=memory)
    default_model = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
    app = AppServer(store, read_memory=memory.document)
    with worker_lock(store.path), OpenAI(
        api_key=key, base_url="https://api.deepseek.com", max_retries=0,
    ) as client, LocalServer(app, token, args.port) as server:
        warning = recover_sandbox()
        if warning:
            print(warning, file=sys.stderr)
        store.recover(registry)
        stop = Event()

        def model_for(name):
            return DeepSeek(client, name or default_model)

        worker = Thread(target=run_queue, args=(store, model_for, registry, stop),
                        kwargs={"prepare_tools": app.tools_for_run}, daemon=True)
        worker.start()
        if args.child:
            Thread(target=_watch_parent, args=(server,), daemon=True).start()
        print(server.server_address[1], flush=True)
        try:
            server.serve_forever(poll_interval=0.1)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            if args.child and args.pause_on_exit:
                store.interrupt_active()
            worker.join(timeout=2)


if __name__ == "__main__":
    main()
