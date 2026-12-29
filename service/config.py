"""为 App Server 和执行端组装任务存储及工具依赖。"""

import os
import sqlite3
from pathlib import Path

from harness.memory.user import UserMemory
from harness.persistence.store import Store
from harness.security.policy import PermissionMode
from harness.tools.math.add import Add
from harness.tools.filesystem.edit_file import EditFile
from harness.tools.filesystem.list_files import ListFiles
from harness.tools.filesystem.read_file import ReadFile
from harness.tools.memory.user import ForgetMemory, Remember, SearchMemory
from harness.tools.registry import ToolRegistry


def store_from_env():
    """按 HARNESS_DB 配置连接任务数据库，供 API 和 Worker 共享。"""
    return Store(os.environ.get("HARNESS_DB", ".miniharness/runs.sqlite3"), workspace=os.getenv("HARNESS_WORKSPACE"))


def user_memory(*, read_only=False) -> UserMemory:
    """在所有工作区按相同规则定位当前用户的数据目录。"""
    home = Path(os.environ.get("HARNESS_HOME", Path.home() / ".miniharness")).expanduser()
    if not home.is_absolute():
        raise ValueError("HARNESS_HOME 必须为绝对路径。")
    return UserMemory(home, read_only=read_only)


def recover_sandbox() -> str | None:
    """关闭 Shell 时也尝试回收残留。清理失败不阻塞其他工具和会话。"""
    if os.name != "nt":
        return None
    from harness.security.sandbox import SandboxUnavailable
    from harness.security.sandbox.windows import WindowsSandbox

    try:
        failed = WindowsSandbox().recover()
        if failed:
            return f"仍有 {len(failed)} 个沙箱待清理，Shell 暂不可用。"
    except (SandboxUnavailable, OSError, sqlite3.Error) as exc:
        return f"沙箱启动清理已推迟：{exc}"
    return None


def tools_for(root: Path, *, approve_reads=False, mode: PermissionMode = PermissionMode.ASK,
              memory: UserMemory | None = None):
    """创建工作区工具。Worker 可要求用户先批准读取文件。"""
    reader = ReadFile(root)
    ask_for = frozenset({reader.name}) if approve_reads else frozenset()
    memory = memory or user_memory(read_only=mode == PermissionMode.READ_ONLY)
    tools = [Add(), ListFiles(root), reader, EditFile(root),
             Remember(memory.save), SearchMemory(memory.search), ForgetMemory(memory.forget)]
    # Windows 默认提供沙箱命令。只读模式不向模型发布 Shell，未知开关值按关闭处理。
    if os.name == "nt" and mode != PermissionMode.READ_ONLY and os.getenv("HARNESS_SHELL", "1") == "1":
        from harness.security.sandbox.windows import WindowsSandbox
        from harness.tools.shell.command import Shell

        tools.append(Shell(root, WindowsSandbox()))
    return ToolRegistry(tools, mode=mode, ask_for=ask_for)
