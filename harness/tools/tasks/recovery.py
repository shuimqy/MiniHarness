"""让模型在会话中查询并恢复用户中断的任务。"""

import json
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field


class ListInterruptedArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResumeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str = Field(min_length=1, max_length=128, description="本会话中待恢复的任务 ID")


class ListInterruptedTasks:
    operation = "session"
    name = "list_interrupted_tasks"
    description = "查询本会话可恢复的中断任务，返回任务 ID、原任务目标和已保存进度。"
    parameters = ListInterruptedArguments
    replay_safe = True

    def __init__(self, list_tasks: Callable[[], list[dict]]):
        self._list_tasks = list_tasks

    def execute(self, arguments: ListInterruptedArguments) -> str:
        return json.dumps(self._list_tasks(), ensure_ascii=False)


class ResumeTask:
    operation = "session"
    name = "resume_task"
    description = (
        "将当前对话的执行交回本会话中指定的中断任务，从它保存的检查点继续。"
        "可用 list_interrupted_tasks 查询任务 ID 和已保存进度。"
    )
    parameters = ResumeArguments
    # 恢复与发起恢复的任务状态在同一事务提交，重试无法重复入队。
    replay_safe = True

    def __init__(self, resume_task: Callable[[str], None]):
        self._resume_task = resume_task

    def execute(self, arguments: ResumeArguments) -> str:
        self._resume_task(arguments.run_id)
        return "原任务已重新入队。"
