"""本地服务固定的沙箱资源边界，不接受模型传入的权限选项。"""

import os
from dataclasses import dataclass
from pathlib import Path

from harness.security.workspace import readable_file


@dataclass(frozen=True)
class SandboxPolicy:
    max_processes: int = 8
    memory_bytes: int = 256 * 1024 * 1024
    output_bytes: int = 16384
    timeout_ms: int = 10000
    max_inputs: int = 16
    file_bytes: int = 1024 * 1024
    network: bool = False

    def __post_init__(self):
        if self.network or min(self.max_processes, self.memory_bytes, self.output_bytes,
                               self.timeout_ms, self.max_inputs, self.file_bytes) <= 0:
            raise ValueError("沙箱不允许联网或无效资源限制。")

    def inputs(self, root: Path, names, home: Path):
        """禁止目录授权、路径别名和访问沙箱自身记录。"""
        if len(names) > self.max_inputs:
            raise ValueError("申请文件过多。")
        paths = set()
        for name in names:
            path = readable_file(root, name)
            if (path != root / name or not path.is_file() or path.is_relative_to(home)
                    or ".." in Path(name).parts or path in paths):
                raise ValueError("仅支持工作区内不重复的普通文件。")
            paths.add(path)
        return sorted(paths)

    def critical_paths(self, root, paths, home):
        """只检查账本、工作区根、根下敏感项和获准文件，不递归遍历整个磁盘。"""
        yield home
        yield home / "ledger.sqlite3"
        if root is not None:
            yield root
            yield from paths
            for path in root.iterdir():
                name = path.name.lower()
                if (name.startswith((".env", "id_")) or name in {".git", ".miniharness", ".aws", ".ssh"}
                        or path.suffix.lower() in {".key", ".pem", ".pfx", ".p12"}):
                    yield path

    def environment(self, system, scratch, workspace):
        values = {k: os.environ[k] for k in (
            "USERPROFILE", "LOCALAPPDATA", "APPDATA", "ProgramData", "SystemDrive",
        ) if k in os.environ}
        values.update(PATH=system, SystemRoot=system.parent, TEMP=scratch, TMP=scratch, windir=system.parent)
        if workspace is not None:
            values.update(WORKSPACE=workspace, PYTHONDONTWRITEBYTECODE="1", PYTEST_ADDOPTS="-p no:cacheprovider")
        return values


DEFAULT_POLICY = SandboxPolicy()
