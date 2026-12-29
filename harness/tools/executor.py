"""统一执行已解析的工具调用，区分明确失败和需要人工核对的异常。"""

from collections.abc import Callable

from pydantic import BaseModel

from harness.core.protocols import Tool, ToolFailed, ToolRejected, ToolResult, VersionedTool
from harness.security.approval import ApprovalExpired
from harness.security.policy import Decision, SecurityPolicy


class ToolExecutor:
    """预览与执行共用服务端的策略，工具只负责自身的操作和资源校验。"""

    def __init__(self, policy: SecurityPolicy):
        self.policy = policy

    def preview(self, tool: Tool, call_id: str, arguments: BaseModel) -> dict[str, str] | ToolResult | None:
        if self.policy.decide(tool, arguments) == Decision.DENY:
            return ToolResult(call_id, "当前权限禁止执行此操作。", False)
        if isinstance(tool, VersionedTool):
            try:
                return tool.preview(arguments)
            except (ValueError, OSError, RuntimeError) as exc:
                return ToolResult(call_id, f"不能生成修改预览：{exc}", False)
        return None

    def execute(
        self, tool: Tool, call_id: str, arguments: BaseModel,
        on_start: Callable[[str, BaseModel], None] | None, *, approved: bool, version: str | None,
    ) -> ToolResult:
        """调用前再次检查，直接使用注册表也不能跳过权限限制。"""
        if not self.policy.permits(tool, arguments, approved):
            return ToolResult(call_id, "当前权限禁止执行，或本次调用尚未批准。", False)
        if version is None and isinstance(tool, VersionedTool) and self.policy.decide(tool, arguments) == Decision.ALLOW:
            preview = self.preview(tool, call_id, arguments)
            if isinstance(preview, ToolResult):
                return preview
            version = preview["version"]
        if on_start:
            on_start(tool.name, arguments.model_copy(deep=True))
        try:
            if isinstance(tool, VersionedTool):
                content = tool.execute(arguments, version=version)
            else:
                content = tool.execute(arguments)
        except ApprovalExpired:
            raise
        except (ToolRejected, ToolFailed) as exc:
            return ToolResult(call_id, str(exc), False)
        except ValueError as exc:
            if not getattr(tool, "replay_safe", False):
                raise
            return ToolResult(call_id, str(exc), False)
        return ToolResult(call_id, content, True)
