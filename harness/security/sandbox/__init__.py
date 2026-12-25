"""进程隔离接口。执行策略由服务端提供，模型仅指定命令和输入文件。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence


@dataclass(frozen=True)
class CommandResult:
    code: int
    output: str
    truncated: bool


class SandboxUnavailable(Exception):
    """在启动命令前遇到错误。"""


class Sandbox(Protocol):
    """在一次性空目录执行本机程序。启动失败和超时均不得回退到普通进程。"""

    def run(self, executable: Path, args: Sequence[str], *, timeout_ms: int) -> int:
        """返回进程退出码。超时抛出 TimeoutError，启动或隔离失败抛出 OSError。"""
        ...

    def shell(self, root: Path, command: str, files: list[str], *, timeout_ms: int) -> CommandResult:
        """对本次批准的文件开放只读访问，合并输出和错误流。"""
        ...
