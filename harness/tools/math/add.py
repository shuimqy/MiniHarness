"""提供可由模型调用的整数加法工具。"""

from pydantic import BaseModel, ConfigDict, Field


# 严格接收两个整数，参数模型也用于生成模型可见的工具定义。
class AddArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", title="整数加法参数")
    a: int = Field(title="第一个加数", description="参与加法的第一个整数。")
    b: int = Field(title="第二个加数", description="参与加法的第二个整数。")


class Add:
    """计算整数之和。重复执行不会产生额外副作用。"""

    replay_safe = True
    operation = "compute"
    name = "add"
    description = "计算两个整数 a 和 b 的和。"
    parameters = AddArguments

    def execute(self, values: AddArguments) -> str:
        """将加法结果转成统一工具接口所需的文本。"""
        return str(values.a + values.b)
