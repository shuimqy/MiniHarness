"""仅对已校验的参数做保守的自动审批判断。隔离与文件边界始终由执行端检查。"""

import re
from pathlib import Path


def routine_command(arguments) -> bool:
    """只放行无输入文件的 cmd 内建命令。禁止扩展、重定向、组合和外部程序。"""
    if arguments is None or getattr(arguments, "files", None) != []:
        return False
    command = getattr(arguments, "command", "")
    return bool(re.fullmatch(r"(?:ver|cd|echo [a-zA-Z0-9 _.,:-]{1,256})", command, re.ASCII | re.I))


def routine_edit(root: Path, arguments) -> bool:
    """仅自动编辑已有普通文本和源码，隐藏目录、链接、配置及启动脚本仍需确认。"""
    if arguments is None or not isinstance(root, Path):
        return False
    relative = Path(getattr(arguments, "path", ""))
    if relative.anchor or any(part.startswith(".") or ":" in part for part in relative.parts):
        return False
    if relative.suffix.lower() not in {
        ".txt", ".md", ".rst", ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".html",
        ".java", ".go", ".rs", ".c", ".cpp", ".h", ".cs", ".vue", ".sql",
    }:
        return False
    path = root / relative
    try:
        return (path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1
                and path.name.lower() not in {"setup.py", "sitecustomize.py", "usercustomize.py", "agents.md"})
    except (OSError, RuntimeError, ValueError):
        return False
