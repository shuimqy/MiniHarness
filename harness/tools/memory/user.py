"""向模型提供跨会话、跨工作区的用户记忆工具。用户目录由服务端绑定。"""

import json
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field


class RememberArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=100, description="简短、稳定的主题名称，例如「依赖管理」")
    content: str = Field(min_length=1, max_length=2000, description="长期偏好或约定，有适用范围时注明范围")


class Remember:
    name = "remember"
    description = "保存用户长期记忆，所有工作区的后续会话都可见。更新约定时沿用原主题。"
    parameters = RememberArguments
    operation = "write"
    replay_safe = False  # 中断后重放旧值可能覆盖其他会话已批准的更新。

    def __init__(self, save: Callable[[str, str], None]):
        self._save = save

    def execute(self, arguments: RememberArguments) -> str:
        self._save(arguments.topic, arguments.content)
        return f"用户长期记忆已保存：{arguments.topic}"


class SearchArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    query: str = Field(default="", max_length=200, description="主题或内容中的短关键词，以空格分隔；留空查看最近记忆")
    limit: int = Field(default=5, ge=1, le=10, description="最多返回的条数")


class SearchMemory:
    name = "search_memory"
    description = "查询用户在各工作区、各会话保存的共享记忆。按关键词匹配主题和内容。"
    parameters = SearchArguments
    operation = "read"
    replay_safe = True

    def __init__(self, search: Callable[[str, int], list[dict[str, str]]]):
        self._search = search

    def execute(self, arguments: SearchArguments) -> str:
        return json.dumps(self._search(arguments.query, arguments.limit), ensure_ascii=False)


class ForgetArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=100, description="待删除记忆的完整主题")
    content: str = Field(min_length=1, max_length=2000, description="该主题当前保存的完整内容")


class ForgetMemory:
    name = "forget_memory"
    description = "按用户要求移除一条跨工作区共享记忆。先查出完整主题和内容，再提交审批。"
    parameters = ForgetArguments
    operation = "write"
    replay_safe = False

    def __init__(self, forget: Callable[[str, str], bool]):
        self._forget = forget

    def execute(self, arguments: ForgetArguments) -> str:
        if self._forget(arguments.topic, arguments.content):
            return f"用户长期记忆已移除：{arguments.topic}"
        return "未移除任何记忆。条目不存在或内容已变化，请重新查询。"
