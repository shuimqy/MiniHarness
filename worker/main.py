"""独立任务进程，负责领取、恢复并执行 SQLite 队列中的任务。"""

import argparse
import os
from pathlib import Path
from threading import Event

from openai import OpenAI

from harness.models.deepseek import DeepSeek
from harness.runtime.worker import run_queue, worker_lock
from service.config import store_from_env, tools_for


def main():
    """启动 Worker，在独占锁下恢复旧任务，再持续领取待处理任务。"""
    parser = argparse.ArgumentParser(description="执行队列中的任务")
    parser.add_argument("--once", action="store_true", help="尝试领取一个任务后退出")
    args = parser.parse_args()
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        parser.error("请设置 DEEPSEEK_API_KEY。")
    store = store_from_env()
    registry = tools_for(Path(os.getenv("HARNESS_WORKSPACE", ".")), approve_reads=True)
    with worker_lock(store.path), OpenAI(api_key=api_key,
                                       base_url="https://api.deepseek.com", max_retries=0) as client:
        store.recover(registry)
        default_model = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")

        def model_for(name):
            return DeepSeek(client, name or default_model)

        run_queue(store, model_for, registry, Event(), once=args.once)


if __name__ == "__main__":
    main()
