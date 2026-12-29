"""本地服务按工具的操作类型决定是否允许本次调用。"""

from dataclasses import dataclass
from enum import StrEnum

from harness.core.protocols import Tool
from harness.security.profiles import PermissionMode
from harness.security.risk import routine_command, routine_edit


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class SecurityPolicy:
    """服务端配置的权限规则，预检、执行和恢复共用同一份。"""

    mode: PermissionMode = PermissionMode.ASK
    ask_for: frozenset[str] = frozenset()

    def decide(self, tool: Tool | None, arguments=None) -> Decision:
        if tool is None:
            return Decision.DENY
        operation = getattr(tool, "operation", None)
        ordinary = operation in {"read", "compute", "session"}
        if not ordinary and self.mode == PermissionMode.READ_ONLY:
            return Decision.DENY
        if tool.name in self.ask_for or getattr(tool, "requires_approval", False):
            return Decision.ASK
        if ordinary:
            return Decision.ALLOW
        if self.mode == PermissionMode.AUTO:
            if operation == "write" and tool.name == "edit_file" and routine_edit(getattr(tool, "root", None), arguments):
                return Decision.ALLOW
            if operation == "execute" and tool.name == "shell" and routine_command(arguments):
                return Decision.ALLOW
        return Decision.ASK

    def permits(self, tool: Tool, arguments, approved: bool) -> bool:
        decision = self.decide(tool, arguments)
        return decision == Decision.ALLOW or (decision == Decision.ASK and approved)
