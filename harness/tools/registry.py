"""登记工具、校验参数并分发调用。审批由运行时处理。"""

from collections.abc import Callable, Sequence

from pydantic import BaseModel, ValidationError

from harness.core.protocols import Tool, ToolCall, ToolResult
from harness.security.approval import ApprovalExpired
from harness.security.policy import Decision, PermissionMode, tool_permission
from harness.tools.filesystem.edit_file import EditFile, EditRejected


class ToolRegistry:
    """按工具名查找实现，并提供审批和重放所需的工具属性。"""

    def __init__(self, tools: Sequence[Tool], *, mode: PermissionMode = PermissionMode.DEFAULT):
        self.mode = PermissionMode(mode)
        self._by_name = {tool.name: tool for tool in tools}
        if len(self._by_name) != len(tools):
            raise ValueError("工具名称不能重复。")

    @property
    def tools(self) -> tuple[Tool, ...]:
        """返回本轮可向模型公开的工具。"""
        return tuple(self._by_name.values())

    def permission(self, call: ToolCall) -> Decision:
        """按服务端选定的权限等级判断本次操作。"""
        return tool_permission(self.mode, self._by_name.get(call.name))

    def preview(self, call: ToolCall, arguments: BaseModel) -> dict[str, str] | ToolResult | None:
        """为编辑生成审批预览，预检失败时返回对应的工具结果。"""
        tool = self._by_name[call.name]
        if isinstance(tool, EditFile):
            try:
                return tool.preview(arguments)
            except (ValueError, OSError, RuntimeError) as exc:
                return ToolResult(call.id, f"不能生成修改预览：{exc}", False)
        return None

    def replay_safe(self, call: ToolCall) -> bool:
        """判断调用能否在进程恢复后重放。未知工具只会产生失败结果。"""
        tool = self._by_name.get(call.name)
        return tool is None or getattr(tool, "replay_safe", False)

    def validate(self, call: ToolCall) -> BaseModel | ToolResult:
        """按工具的参数模型解析 JSON。查找或校验失败时返回关联原调用的错误。"""
        tool = self._by_name.get(call.name)
        if tool is None:
            return ToolResult(call.id, f"找不到工具“{call.name}”，请检查工具名称。", False)
        try:
            return tool.parameters.model_validate_json(call.arguments)
        except ValidationError:
            return ToolResult(call.id, "工具参数无效，请按工具说明检查 JSON 字段和类型。", False)

    def execute(
        self, call: ToolCall, on_start: Callable[[str, BaseModel], None] | None = None,
        *, approved: bool = False, version: str | None = None,
    ) -> ToolResult:
        """校验参数并调用工具，在执行前通知可选的观察回调。"""
        arguments = self.validate(call)
        if isinstance(arguments, ToolResult):
            return arguments
        tool = self._by_name[call.name]
        decision = self.permission(call)
        if decision == Decision.DENY or (decision == Decision.ASK and not approved):
            return ToolResult(call.id, "当前权限禁止执行，或本次调用尚未批准。", False)
        if on_start:
            on_start(call.name, arguments)
        try:
            content = tool.execute(arguments, version=version) if isinstance(tool, EditFile) else tool.execute(arguments)
        except ApprovalExpired:
            raise
        except EditRejected as exc:
            return ToolResult(call.id, str(exc), False)
        except ValueError as exc:
            if not self.replay_safe(call):
                raise  # 有副作用的工具可能已经执行，交给运行时核对。
            return ToolResult(call.id, str(exc), False)
        return ToolResult(call.id, content, True)
