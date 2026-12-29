"""App Server 的会话、任务控制及事件接口。"""

import base64
from collections.abc import Callable
from functools import partial
import json
from pathlib import Path

from pydantic import ValidationError

from harness.context.config import ContextConfig
from harness.context.messages import with_user_memory
from harness.persistence.errors import Conflict, QuotaExceeded
from harness.persistence.store import TERMINAL, Store
from harness.security.profiles import PermissionMode, profiles
from harness.security.workspace import check_file_content, readable_file
from harness.tools.registry import ToolRegistry
from harness.tools.filesystem.list_files import ListFiles, ListFilesArguments
from service.protocol import Directory, RequestParams, SetPermissions, TurnPage
from harness.tools.tasks.recovery import ListInterruptedTasks, ResumeTask
from service.protocol import Decision, EventQuery, RequestError, Resolution, RunRef, SessionList, SessionRef, StartTurn


SYSTEM_PROMPT = (
    "你是 MiniHarness 本地助手。根据用户的问题作答，需要时使用提供的工具。"
    "用户长期记忆在各工作区共享。可保存用户确认的长期偏好和约定；有项目范围的约定要注明适用项目。"
)


class AppServer:
    """为各种客户端提供相同的任务操作，执行端从同一个库领取任务。"""

    def __init__(self, store: Store, *, read_memory: Callable[[], str] | None = None,
                 mode: PermissionMode = PermissionMode.ASK):
        self._default_mode = PermissionMode(mode)
        self._store = store
        self._read_memory = read_memory
        self._methods = {
            "permissions/list": (RequestParams, self._profiles),
            "permissions/get": (SessionRef, self._get_permission),
            "permissions/set": (SetPermissions, self._set_permission),
            "session/list": (SessionList, self._list_sessions),
            "session/open": (SessionRef, self._open_session),
            "session/turns": (TurnPage, self._turns),
            "workspace/list": (Directory, self._directory),
            "workspace/preview": (Directory, self._preview),
            "turn/continue": (RunRef, self._continue),
            "turn/start": (StartTurn, self.start_turn),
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

    def _profiles(self, params: RequestParams) -> dict:
        return {"profiles": profiles(self._default_mode == PermissionMode.READ_ONLY)}

    def _mode(self, session_id):
        if not session_id:
            return self._default_mode
        saved = self._store.session_permission(session_id)
        if self._default_mode == PermissionMode.READ_ONLY:
            return PermissionMode.READ_ONLY
        return PermissionMode(saved) if saved else self._default_mode

    def _get_permission(self, params: SessionRef) -> dict:
        return {"mode": self._mode(params.session_id).value}

    def _set_permission(self, params: SetPermissions) -> dict:
        if self._default_mode == PermissionMode.READ_ONLY and params.mode != "read-only":
            raise Conflict("本地服务已锁定为只读模式。")
        mode = self._store.session_permission(params.session_id, change=params.mode, default=self._default_mode.value)
        return {"mode": mode}

    def _list_sessions(self, params: SessionList) -> dict:
        return self._store.list_sessions(params.offset)

    def _directory(self, params: Directory) -> dict:
        try:
            listing = ListFiles(Path(self._store.workspace))
            return {"entries": json.loads(listing.execute(ListFilesArguments(path=params.path)))}
        except (ValueError, OSError) as exc:
            raise RequestError("invalid_path", str(exc)) from exc

    def _preview(self, params: Directory) -> dict:
        """用户主动打开的本地预览，内容不进入模型上下文。"""
        try:
            path = readable_file(Path(self._store.workspace), params.path)
            if not path.is_file():
                raise ValueError("请选择普通文件。")
            with path.open("rb") as source:
                raw = source.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("文件超过 1 MiB 预览上限。")
            images = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpeg", b"GIF8": "gif"}
            if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
                images[b"RIFF"] = "webp"
            for signature, kind in images.items():
                if raw.startswith(signature):
                    return {"image": f"data:image/{kind};base64," + base64.b64encode(raw).decode("ascii")}
            check_file_content(raw)
            return {"text": raw.decode("utf-8-sig")}
        except (OSError, UnicodeError, RuntimeError) as exc:
            raise RequestError("preview", "文件不存在或预览格式不受支持。") from exc
        except ValueError as exc:
            raise RequestError("preview", str(exc)) from exc

    def _turns(self, params: TurnPage) -> dict:
        return self._store.turn_page(params.session_id, params.before)

    def _continue(self, params: RunRef) -> dict:
        self._store.resume_interrupted(params.run_id)
        return self._status(params)

    def _open_session(self, params: SessionRef) -> dict:
        try:
            return self._store.session_preview(params.session_id)
        except KeyError as exc:
            raise RequestError("not_found", "当前工作区没有这个会话。") from exc

    def start_turn(self, params: StartTurn) -> dict:
        """每轮加载共享的用户记忆，再由 Store 读取本会话已完成的对话历史。"""
        document = self._read_memory() if self._read_memory else ""
        try:
            context = ContextConfig.from_env()
        except ValueError as exc:
            raise RequestError("invalid_context", f"上下文配置无效：{exc}") from exc
        prompt = with_user_memory(SYSTEM_PROMPT, document, context.context_window)
        return {"run_id": self._store.submit(**params.model_dump(), system_prompt=prompt, context=context)}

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
        registry = registry.for_mode(self._mode(session_id))
        list_tasks = partial(self._store.interrupted_tasks, session_id, row["parent_run_id"])
        if session_id is None or not list_tasks():
            return registry
        resume_task = partial(self._store.continue_run, row["id"])
        return registry.extended(ListInterruptedTasks(list_tasks), ResumeTask(resume_task))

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
