"""为 App Server 和执行端组装任务存储及工具依赖。"""

import os
from pathlib import Path

from harness.persistence.store import Store
from harness.tools.add import Add
from harness.tools.list_files import ListFiles
from harness.tools.read_file import ReadFile
from harness.tools.registry import ToolRegistry


def store_from_env():
    """按 HARNESS_DB 配置连接任务数据库，供 API 和 Worker 共享。"""
    return Store(os.environ.get("HARNESS_DB", ".miniharness/runs.sqlite3"))


def tools_for(root: Path, *, approve_reads=False):
    """创建工作区工具。Worker 可要求用户先批准读取文件。"""
    reader = ReadFile(root)
    reader.requires_approval = approve_reads
    return ToolRegistry([Add(), ListFiles(root), reader])
