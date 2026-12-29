"""只通过注入的隔离后端执行用户批准的命令。"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from harness.core.protocols import ToolFailed, ToolRejected
from harness.security.sandbox import Sandbox, SandboxUnavailable
from harness.security.sandbox.policy import DEFAULT_POLICY


class ShellArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    command: str = Field(min_length=1, max_length=4096, description="单行 Windows cmd 命令")
    files: list[str] = Field(default_factory=list, max_length=DEFAULT_POLICY.max_inputs, description="申请临时只读权限的工作区相对文件路径")

    @field_validator("command")
    @classmethod
    def visible_command(cls, text):
        if not text.strip() or not text.isprintable():
            raise ValueError("命令必须是可显示的单行文本。")
        return text

    @field_validator("files")
    @classmethod
    def relative_files(cls, names):
        for name in names:
            path = Path(name)
            if (not name.isprintable() or len(name) > 512 or not path.parts or path.anchor
                    or ":" in name or ".." in path.parts):
                raise ValueError("必须指定工作区相对文件路径。")
        return names


class Shell:
    name = "shell"
    operation = "execute"
    replay_safe = False
    parameters = ShellArguments
    description = (
        "在 Windows 沙箱临时目录执行一次 cmd 命令，按会话权限审批。"
        "只读访问 files 列出的工作区文本文件，例如 find /v \"\" < \"%WORKSPACE%\\main.py\"。"
        "临时目录会清空，无网络能力。修改工作区请使用 edit_file。"
    )

    def __init__(self, root: Path, sandbox: Sandbox):
        self.root = root.resolve(strict=True)
        self.sandbox = sandbox

    def execute(self, arguments: ShellArguments) -> str:
        try:
            result = self.sandbox.shell(self.root, arguments.command, arguments.files, timeout_ms=DEFAULT_POLICY.timeout_ms)
        except SandboxUnavailable as exc:
            raise ToolRejected(str(exc)) from exc
        content = f"退出码 {result.code}\n{result.output}"
        if result.truncated:
            content += "\n[输出超过 16 KiB，已截断]"
        if result.code:
            raise ToolFailed(content)
        return content
