"""App Server 的会话、任务控制及事件接口。"""

from pydantic import ValidationError

from harness.persistence.errors import Conflict, QuotaExceeded
from harness.persistence.store import TERMINAL, Store
from harness.tools.registry import ToolRegistry
from service.protocol import Decision, EventQuery, RequestError, Resolution, RunRef, StartTurn
from service.task_tools import ListInterruptedTasks, ResumeTask


class AppServer:
    """为各种客户端提供相同的任务操作，执行端从同一个库领取任务。"""

    def __init__(self, store: Store):
        self._store = store
        self._methods = {
            "turn/start": (StartTurn, self._start),
            "turn/status": (RunRef, self._status),
            "turn/interrupt": (RunRef, self._interrupt),
            "turn/approve": (Decision, self._approve),
            "turn/resume": (Resolution, self._resume),
            "turn/events": (EventQuery, self._events),
        }

    def request(self, method: str, params: dict) -> dict:
        """验证统一协议参数，分发到对应的任务操作。"""
        operation = self._methods.get(method)
        if operation is None:
            raise RequestError("unknown_method", "未知的 App Server 操作。")
        schema, action = operation
        try:
            parsed = schema.model_validate(params)
        except ValidationError as exc:
            fields = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
            raise RequestError("invalid_params", "请求参数无效。", fields) from exc
        try:
            return action(parsed)
        except KeyError as exc:
            raise RequestError("not_found", "任务不存在。") from exc
        except Conflict as exc:
            raise RequestError("conflict", str(exc)) from exc
        except QuotaExceeded as exc:
            raise RequestError("quota", str(exc)) from exc

    def _start(self, params: StartTurn) -> dict:
        return {"run_id": self._store.submit(**params.model_dump())}

    def _status(self, params: RunRef) -> dict:
        snapshot = self._store.public(params.run_id)
        snapshot["terminal"] = snapshot["status"] in TERMINAL
        return snapshot

    def _interrupt(self, params: RunRef) -> dict:
        run_id = self._store.interrupt(params.run_id)
        return self._status(RunRef(run_id=run_id))

    def tools_for_run(self, row, registry: ToolRegistry) -> ToolRegistry:
        """在会话有可恢复任务时，给模型提供该会话的查询和恢复工具。"""
        session_id = row["session_id"]
        if session_id is None or not self._store.interrupted_tasks(session_id):
            return registry
        return ToolRegistry([*registry.tools, ListInterruptedTasks(self._store, session_id),
                             ResumeTask(self._store, row["id"])])

    def _approve(self, params: Decision) -> dict:
        self._store.decision(params.run_id, params.binding, params.allow)
        return self._status(params)

    def _resume(self, params: Resolution) -> dict:
        self._store.resume(params.run_id, params.binding, params.result, params.success)
        return self._status(params)

    def _events(self, params: EventQuery) -> dict:
        # 先读状态，再取事件。读到终态时，对应事件已经随状态一起提交。
        status = self._store.status(params.run_id)
        events = self._store.events(params.run_id, params.after)
        return {"events": events, "finished": status in TERMINAL and not events}
