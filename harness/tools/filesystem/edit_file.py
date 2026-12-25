"""预览并原子替换工作区文本文件中的一处匹配。"""

import codecs
import difflib
import hashlib
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field

from harness.core.protocols import ToolRejected
from harness.security.approval import ApprovalExpired
from harness.security.workspace import check_file_content, readable_file


class EditArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(min_length=1, description="已有 UTF-8 文件的工作区相对路径")
    old_text: str = Field(min_length=1, description="要替换的原文，必须唯一匹配")
    new_text: str = Field(description="替换后的文本，空字符串表示删除这段文字")


class EditRejected(ToolRejected):
    """文件尚未被本次调用修改，可以将原因直接返回给模型。"""


def _version(path: Path, raw: bytes) -> str:
    return hashlib.sha256(os.fsencode(path) + b"\0" + raw).hexdigest()


class EditFile:
    name = "edit_file"
    description = "精确替换工作区已有 UTF-8 文件中的一处文本，修改前展示差异并等候用户批准。"
    parameters = EditArguments
    replay_safe = False
    operation = "write"

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def _read(self, requested):
        path = readable_file(self.root, requested)
        if not path.is_file():
            raise ValueError("请选择工作区内已有的普通文件。")
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("文件超过 1 MiB 编辑上限。")
        check_file_content(raw)
        return path, raw

    def _prepare(self, args):
        path, raw = self._read(args.path)
        before = raw.decode("utf-8-sig")
        old, new = args.old_text, args.new_text
        if "\r\n" in before and "\n" not in before.replace("\r\n", ""):
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        index = before.find(old)
        if index < 0 or before.find(old, index + 1) >= 0:
            raise ValueError("原文须在文件中恰好匹配一处，请重新读取并选择唯一片段。")
        if old == new:
            raise ValueError("替换前后文本相同。")
        after = before[:index] + new + before[index + len(old):]
        content = (codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b"") + after.encode()
        if len(content) > 1024 * 1024:
            raise ValueError("编辑后的文件超过 1 MiB。")
        check_file_content(content)
        return path, _version(path, raw), before, after, content

    def preview(self, args: EditArguments) -> dict[str, str]:
        """生成实际改动，保留末行换行状态，让批准绑定同一文件版本。"""
        path, version, before, after, _ = self._prepare(args)
        relative = str(path.relative_to(self.root))
        lines = difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                     fromfile=relative, tofile=relative)
        diff = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
        if len(diff.encode()) > 64 * 1024:
            raise ValueError("本次差异过长，请缩小单次修改范围。")
        return {"path": relative, "version": version, "diff": diff}

    def execute(self, args: EditArguments, *, version: str | None = None) -> str:
        """重新检查批准版本，在同一目录写好临时文件后原子替换。"""
        if not version:
            raise EditRejected("修改文件需要批准当前差异。")
        temporary = None
        try:
            path, current, _, _, content = self._prepare(args)
            if current != version:
                raise ApprovalExpired("文件已变化，需要重新审批。")
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
            target, latest = self._read(args.path)
            if _version(target, latest) != version:
                raise ApprovalExpired("文件已变化，需要重新审批。")
            os.replace(temporary, target)
        except ApprovalExpired:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise EditRejected(f"修改未执行：{exc}") from exc
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        return f"已修改 {args.path}。"
