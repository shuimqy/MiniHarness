"""用非文件工具验证执行器与权限策略的边界。"""

import unittest
from unittest.mock import Mock

from pydantic import BaseModel

from harness.core.protocols import ToolCall, ToolRejected, ToolResult
from harness.security.policy import PermissionMode
from harness.tools.registry import ToolRegistry


class Arguments(BaseModel):
    value: str


class Publish:
    name = "publish"
    description = "模拟带版本的写入"
    parameters = Arguments

    def preview(self, args):
        return {"version": "42", "path": "draft", "diff": args.value}

    def execute(self, args, *, version):
        if version != "42":
            raise ToolRejected("版本不匹配")
        return args.value


class ExecutorTests(unittest.TestCase):
    call = ToolCall("id", "publish", '{"value":"原文"}')

    def test_unknown_operation_requires_approval_and_preserves_arguments(self):
        registry = ToolRegistry([Publish()])
        plan = registry.prepare(self.call)
        self.assertTrue(plan.needs_approval)
        self.assertFalse(plan.replay_safe)
        self.assertEqual(plan.preview["version"], "42")
        observer = Mock()
        self.assertFalse(registry.execute(self.call, observer, version="42").success)
        observer.assert_not_called()

        def change_copy(name, args):
            args.value = "其他内容"

        result = registry.execute(self.call, change_copy, approved=True, version="42")
        self.assertEqual(result, ToolResult("id", "原文", True))

    def test_read_only_blocks_preview_and_execution_even_with_approval(self):
        tool = Publish()
        tool.preview = Mock()
        tool.execute = Mock()
        registry = ToolRegistry([tool], mode=PermissionMode.READ_ONLY)
        self.assertFalse(registry.prepare(self.call).success)
        self.assertFalse(registry.preview(self.call, registry.validate(self.call)).success)
        self.assertFalse(registry.execute(self.call, approved=True, version="42").success)
        tool.preview.assert_not_called()
        tool.execute.assert_not_called()

    def test_only_definite_rejections_become_normal_failures(self):
        tool = Publish()
        registry = ToolRegistry([tool])
        result = registry.execute(self.call, approved=True, version="41")
        self.assertEqual(result, ToolResult("id", "版本不匹配", False))
        tool.execute = Mock(side_effect=ValueError("结果未知"))
        with self.assertRaisesRegex(ValueError, "结果未知"):
            registry.execute(self.call, approved=True, version="42")
