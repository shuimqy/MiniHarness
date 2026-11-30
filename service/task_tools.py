"""让模型在会话中查询并恢复用户中断的任务。"""

import json

from pydantic import BaseModel, ConfigDict, Field

from harness.persistence.store import Store


class ListInterruptedArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResumeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str = Field(min_length=1, max_length=128, description="本会话中待恢复的任务 ID")


class ListInterruptedTasks:
    name = "list_interrupted_tasks"
    description = "查询本会话可恢复的中断任务，返回任务 ID、原任务目标和已保存进度。"
    parameters = ListInterruptedArguments
    replay_safe = True

    def __init__(self, store: Store, session_id: str):
        self._store = store
        self._session_id = session_id

    def execute(self, arguments: ListInterruptedArguments) -> str:
        return json.dumps(self._store.interrupted_tasks(self._session_id), ensure_ascii=False)


class ResumeTask:
    name = "resume_task"
    description = (
        "将当前对话的执行交回本会话中指定的中断任务，从它保存的检查点继续。"
        "可用 list_interrupted_tasks 查询任务 ID 和已保存进度。"
    )
    parameters = ResumeArguments
    # 恢复与发起恢复的任务状态在同一事务提交，重试无法重复入队。
    replay_safe = True

    def __init__(self, store: Store, current_id: str):
        self._store = store
        self._current_id = current_id

    def execute(self, arguments: ResumeArguments) -> str:
        self._store.continue_run(self._current_id, arguments.run_id)
        return "原任务已重新入队。"
