"""登记工具、校验参数并分发调用。审批由运行时处理。"""

from collections.abc import Callable, Sequence

from pydantic import BaseModel, ValidationError

from harness.core.protocols import Tool, ToolCall, ToolResult


class ToolRegistry:
    """按工具名查找实现，并提供审批和重放所需的工具属性。"""

    def __init__(self, tools: Sequence[Tool]):
        self._by_name = {tool.name: tool for tool in tools}
        if len(self._by_name) != len(tools):
            raise ValueError("工具名称不能重复。")

    @property
    def tools(self) -> tuple[Tool, ...]:
        """返回本轮可向模型公开的工具。"""
        return tuple(self._by_name.values())

    def requires_approval(self, call: ToolCall) -> bool:
        """查询工具审批规则。未显式配置时，无法安全重放的工具须审批。"""
        tool = self._by_name.get(call.name)
        return tool is not None and getattr(tool, "requires_approval", not self.replay_safe(call))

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
    ) -> ToolResult:
        """校验参数并调用工具，在执行前通知可选的观察回调。"""
        arguments = self.validate(call)
        if isinstance(arguments, ToolResult):
            return arguments
        tool = self._by_name[call.name]
        if on_start:
            on_start(call.name, arguments)
        try:
            content = tool.execute(arguments)
        except ValueError as exc:
            if not self.replay_safe(call):
                raise  # 有副作用的工具可能已经执行，交给运行时核对。
            return ToolResult(call.id, str(exc), False)
        return ToolResult(call.id, content, True)
