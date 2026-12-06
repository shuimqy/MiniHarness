"""本地服务按工具的操作类型决定是否允许本次调用。"""

from enum import StrEnum

from harness.core.protocols import Tool


class PermissionMode(StrEnum):
    DEFAULT = "default"
    READ_ONLY = "read-only"


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


def tool_permission(mode: PermissionMode, tool: Tool | None) -> Decision:
    """写入和未声明用途的工具采取相同限制。读取工具可要求逐次审批。"""
    operation = getattr(tool, "operation", None)
    if operation not in {"read", "compute", "session"}:
        return Decision.DENY if mode == PermissionMode.READ_ONLY else Decision.ASK
    return Decision.ASK if getattr(tool, "requires_approval", False) else Decision.ALLOW
