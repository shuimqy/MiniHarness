"""本地服务按工具的操作类型决定是否允许本次调用。"""

from dataclasses import dataclass
from enum import StrEnum

from harness.core.protocols import Tool


class PermissionMode(StrEnum):
    DEFAULT = "default"
    READ_ONLY = "read-only"


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class SecurityPolicy:
    """服务端配置的权限规则，预检、执行和恢复共用同一份。"""

    mode: PermissionMode = PermissionMode.DEFAULT
    ask_for: frozenset[str] = frozenset()

    def decide(self, tool: Tool | None) -> Decision:
        if tool is None:
            return Decision.DENY
        if getattr(tool, "operation", None) not in {"read", "compute", "session"}:
            return Decision.DENY if self.mode == PermissionMode.READ_ONLY else Decision.ASK
        if tool.name in self.ask_for or getattr(tool, "requires_approval", False):
            return Decision.ASK
        return Decision.ALLOW

    def permits(self, tool: Tool, approved: bool) -> bool:
        decision = self.decide(tool)
        return decision == Decision.ALLOW or (decision == Decision.ASK and approved)
