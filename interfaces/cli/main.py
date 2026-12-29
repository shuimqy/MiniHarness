"""终端客户端。通过本地接口提交任务、订阅事件并处理交互。"""

import argparse
import os
import sys
import time
import uuid
from contextlib import nullcontext
from pathlib import Path
from sqlite3 import Error as SQLiteError

from interfaces.cli.permissions import permissions
from interfaces.cli.sessions import choose_session
from interfaces.local import TOKEN_ENV, LocalClient, launch_local_server
from service.protocol import RequestError
from service.config import user_memory
from harness.context.config import DEFAULT_TASK_TOKENS
from harness.memory.legacy import workspace_document


def _show_edit(preview: dict) -> None:
    """显示实际差异，将文件中可能改变终端显示的控制字符转为可见文本。"""
    print(f"请求修改 {preview['path']!r}")
    diff = preview["diff"].replace("\r\n", "\n")
    print("".join(c if c == "\n" or c.isprintable() else ascii(c)[1:-1] for c in diff), end="")


def _confirm(pending: dict) -> bool:
    """显示 App Server 返回的审批参数并获取用户决定。"""
    if "preview" in pending:
        _show_edit(pending["preview"])
        prompt = "允许这次修改吗？[y/N] "
    else:
        if pending["tool"] == "shell":
            print("Windows 沙箱 · 为列出的真实文件临时添加只读权限，输出将发送给模型。")
        prompt = f"允许 {pending['tool']!r} 使用参数 {pending['arguments']!r} 吗？[y/N] "
    try:
        return input(prompt).strip().lower() == "y"
    except EOFError:
        return False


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
            pending = status["pending"]
            if interactive:
                if "preview" in pending:
                    _show_edit(pending["preview"])
                else:
                    print(f"待核对调用 {pending['tool']!r}，参数 {pending['arguments']!r}")
                outcome = input("请先核对实际结果，再输入 y 表示已生效，n 表示未生效，回车暂缓：").strip().lower()
                if outcome in {"y", "n"}:
                    applied = outcome == "y"
                    client.request("turn/resume", {"run_id": run_id, "binding": pending["binding"],
                                   "success": applied, "result": "人工确认操作已生效。" if applied else "人工确认操作未生效。"})
                    continue
            raise RequestError("uncertain", f"任务 {run_id} 等待人工核对，可用 --review {run_id} 接回此任务。")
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
    print("/resume 选择会话  /permissions 设置权限  /exit 退出")
    print(f"会话 ID {options['session_id']}")
    try:
        while True:
            prompt = input("你> ").strip()
            if prompt == "/exit":
                return
            if not prompt:
                continue
            try:
                if prompt.split(maxsplit=1)[0] == "/permissions":
                    permissions(client, options["session_id"], prompt[len("/permissions"):].strip())
                    continue
                if prompt == "/resume":
                    options["session_id"] = choose_session(client, options["session_id"])
                    continue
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
    parser.add_argument("--review", metavar="任务ID", help="接回已有任务，查看进度或核对中断时的文件修改。")
    parser.add_argument("--session", help="沿用指定会话 ID。默认为本次交互生成会话。")
    parser.add_argument("--import-memory", type=Path, metavar="旧工作区", help="将指定旧工作区的记忆合并到用户长期记忆。")
    parser.add_argument("--max-steps", type=int, default=8, metavar="次数")
    parser.add_argument("--model", default=os.getenv("DEEPSEEK_MODEL"))
    parser.add_argument("--timeout", type=int, default=120, metavar="秒")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_TASK_TOKENS, metavar="数量")
    args = parser.parse_args()
    if args.import_memory is not None:
        if args.connect or args.review or args.prompt:
            parser.error("--import-memory 是独立的本地操作。")
        if os.getenv("HARNESS_PERMISSION_MODE", "ask") not in {"default", "ask", "auto"}:
            parser.error("只读模式禁止导入记忆。")
        try:
            source = args.import_memory.resolve(strict=True)
            if not source.is_dir():
                parser.error("请选择旧工作区目录。")
            memory = user_memory()
            imported = memory.import_document(source.name, workspace_document(source))
        except (OSError, ValueError, SQLiteError) as exc:
            parser.exit(1, f"导入失败：{exc}\n")
        print(f"已导入到 {memory.path}" if imported else "没有需要导入的记忆。")
        return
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
            if args.review:
                print(_follow(client, args.review, interactive=True))
            elif args.prompt is None:
                chat(client, options)
            else:
                print(run_turn(client, args.prompt, options, interactive=False))
    except RequestError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
