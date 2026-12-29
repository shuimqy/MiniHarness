"""登记工具、校验参数并分发调用。审批由运行时处理。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from harness.core.protocols import Tool, ToolCall, ToolResult
from harness.security.policy import Decision, PermissionMode, SecurityPolicy
from harness.tools.executor import ToolExecutor


@dataclass(frozen=True)
class CallPlan:
    """一次预检结果。审批之后仍需重新预检，避免使用过期的版本。"""

    needs_approval: bool
    replay_safe: bool
    preview: dict[str, str] | None = None


class ToolRegistry:
    """按工具名查找实现，并提供审批和重放所需的工具属性。"""

    def __init__(self, tools: Sequence[Tool], *, mode: PermissionMode = PermissionMode.ASK,
                 ask_for: frozenset[str] = frozenset()):
        self._executor = ToolExecutor(SecurityPolicy(PermissionMode(mode), frozenset(ask_for)))
        self._by_name = {tool.name: tool for tool in tools}
        if len(self._by_name) != len(tools):
            raise ValueError("工具名称不能重复。")

    @property
    def mode(self) -> PermissionMode:
        return self._executor.policy.mode

    def for_mode(self, mode: PermissionMode) -> "ToolRegistry":
        """派生独立工具视图，不能突破服务端只读上限。"""
        if self.mode == PermissionMode.READ_ONLY or self.mode == mode:
            return self
        tools = [tool for tool in self.tools if mode != PermissionMode.READ_ONLY or tool.name != "shell"]
        return ToolRegistry(tools, mode=mode, ask_for=self._executor.policy.ask_for)

    def extended(self, *tools: Tool) -> "ToolRegistry":
        """添加会话工具时保留原有审批要求。"""
        return ToolRegistry([*self.tools, *tools], mode=self.mode, ask_for=self._executor.policy.ask_for)

    @property
    def tools(self) -> tuple[Tool, ...]:
        """返回本轮可向模型公开的工具。"""
        return tuple(self._by_name.values())

    def permission(self, call: ToolCall) -> Decision:
        """按服务端选定的权限等级判断本次操作。"""
        arguments = self.validate(call)
        if isinstance(arguments, ToolResult):
            return Decision.DENY
        return self._executor.policy.decide(self._by_name[call.name], arguments)

    def preview(self, call: ToolCall, arguments: BaseModel) -> dict[str, str] | ToolResult | None:
        """为编辑生成审批预览，预检失败时返回对应的工具结果。"""
        return self._executor.preview(self._by_name[call.name], call.id, arguments)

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

    def prepare(self, call: ToolCall) -> CallPlan | ToolResult:
        """先校验和鉴权，拒绝的调用不生成预览，也不访问目标文件。"""
        arguments = self.validate(call)
        if isinstance(arguments, ToolResult):
            return arguments
        decision = self._executor.policy.decide(self._by_name[call.name], arguments)
        if decision == Decision.DENY:
            return ToolResult(call.id, "当前权限禁止执行此操作。", False)
        ask = decision == Decision.ASK
        preview = self.preview(call, arguments)
        if isinstance(preview, ToolResult):
            return preview
        return CallPlan(ask, self.replay_safe(call), preview)

    def execute(
        self, call: ToolCall, on_start: Callable[[str, BaseModel], None] | None = None,
        *, approved: bool = False, version: str | None = None,
    ) -> ToolResult:
        """校验参数并调用工具，在执行前通知可选的观察回调。"""
        arguments = self.validate(call)
        if isinstance(arguments, ToolResult):
            return arguments
        tool = self._by_name[call.name]
        return self._executor.execute(tool, call.id, arguments, on_start, approved=approved, version=version)
