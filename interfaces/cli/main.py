"""终端客户端。通过本地接口提交任务、订阅事件并处理交互。"""

import argparse
import os
import sys
import time
import uuid
from contextlib import nullcontext

from interfaces.local import TOKEN_ENV, LocalClient, launch_local_server
from service.protocol import RequestError


def _confirm(pending: dict) -> bool:
    """显示 App Server 返回的审批参数并获取用户决定。"""
    return input(f"允许 {pending['tool']!r} 使用参数 {pending['arguments']!r} 吗？[y/N] ").strip().lower() == "y"


def _follow(client: LocalClient, run_id: str, interactive: bool) -> str:
    """查询当前任务、显示工具事件，并在需要时提交审批决定。"""
    after = 0
    while True:
        status = client.request("turn/status", {"run_id": run_id})
        events = client.request("turn/events", {"run_id": run_id, "after": after})["events"]
        for event in events:
            after = event["id"]
            if interactive and event["kind"] == "tool_started":
                print(f"正在调用工具：{event['details']['tool']}", flush=True)

        if status["status"] == "redirected":
            run_id, after = status["resumed_run_id"], status["resume_after"]
            if interactive:
                print(f"正在继续任务 {run_id}。", flush=True)
            continue
        if status["status"] == "completed":
            return status["answer"]
        if status["status"] == "interrupted":
            return "本轮已中断，进度已保存。"
        if status["status"] == "cancelled":
            return "本轮已取消。"
        if status["terminal"]:
            raise RequestError("failed", status["error"] or "任务执行失败。")
        if status["status"] == "uncertain":
            raise RequestError("uncertain", f"任务 {run_id} 的工具结果需要人工核对。")
        if status["status"] == "approval":
            pending = status["pending"]
            allow = _confirm(pending) if interactive or sys.stdin.isatty() else False
            client.request("turn/approve", {"run_id": run_id, "binding": pending["binding"], "allow": allow})
        time.sleep(0.1)


def run_turn(client: LocalClient, prompt: str, options: dict, *, interactive: bool) -> str:
    """启动任务。收到中断按键时，请求 App Server 保存进度。"""
    run_id = client.request("turn/start", {"prompt": prompt, **options})["run_id"]
    try:
        return _follow(client, run_id, interactive)
    except KeyboardInterrupt:
        status = client.request("turn/interrupt", {"run_id": run_id})
        if status["status"] == "cancelled":
            return "本轮已取消。"
        if status["status"] == "interrupted":
            return "本轮已中断，进度已保存。"
        if status["status"] == "completed":
            return status["answer"]
        return f"已发送中断请求，任务 {status['run_id']} 的当前状态为 {status['status']}。"


def chat(client: LocalClient, options: dict) -> None:
    """接收多个用户输入，用同一个会话 ID 执行各轮任务。"""
    print("输入任务开始对话，输入 /exit 退出。")
    print(f"会话 ID {options['session_id']}")
    try:
        while True:
            prompt = input("你> ").strip()
            if prompt == "/exit":
                return
            if not prompt:
                continue
            try:
                answer = run_turn(client, prompt, options, interactive=True)
            except RequestError as exc:
                print(str(exc), file=sys.stderr)
                continue
            print(f"助手> {answer}")
    except (EOFError, KeyboardInterrupt):
        print()


def main():
    """连接独立本地服务器或启动当前终端专用的 App Server。"""
    parser = argparse.ArgumentParser(description="通过本地 App Server 与 MiniHarness 对话。")
    parser.add_argument("prompt", nargs="?", metavar="任务", help="省略时进入交互对话。")
    parser.add_argument("--connect", type=int, metavar="端口", help="连接已启动的本机 App Server。")
    parser.add_argument("--session", help="沿用指定会话 ID。默认为本次交互生成会话。")
    parser.add_argument("--max-steps", type=int, default=8, metavar="次数")
    parser.add_argument("--model", default=os.getenv("DEEPSEEK_MODEL"))
    parser.add_argument("--timeout", type=int, default=120, metavar="秒")
    parser.add_argument("--max-tokens", type=int, default=32768, metavar="数量")
    args = parser.parse_args()
    if min(args.max_steps, args.timeout, args.max_tokens) <= 0:
        parser.error("执行预算必须大于零。")
    if args.connect is not None:
        token = os.getenv(TOKEN_ENV)
        if not token or not 1 <= args.connect <= 65535:
            parser.error(f"请指定有效端口并设置 {TOKEN_ENV}。")
        connection = nullcontext(LocalClient(args.connect, token))
    else:
        if not os.getenv("DEEPSEEK_API_KEY"):
            parser.exit(2, "请先设置环境变量 DEEPSEEK_API_KEY。\n")
        connection = launch_local_server()

    options = {
        "session_id": args.session or (uuid.uuid4().hex if args.prompt is None else None),
        "model": args.model,
        "max_steps": args.max_steps,
        "max_tokens": args.max_tokens,
        "timeout": args.timeout,
    }
    try:
        with connection as client:
            if args.prompt is None:
                chat(client, options)
            else:
                print(run_turn(client, args.prompt, options, interactive=False))
    except RequestError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
