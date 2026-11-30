"""使用 SQLite 保存任务状态、执行检查点和事件。

`runs` 保存任务的最新快照，供 Worker 继续执行。`events` 按递增 ID
记录任务变化，供 API 查询和 SSE 补发。每次状态变更与对应事件一同提交。
"""

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from harness.core.protocols import ToolResult
from harness.persistence.errors import Conflict, QuotaExceeded
from harness.runtime.state import State

# 等待审批或人工核对的任务还可能继续，事件订阅应保持打开。
TERMINAL = {"completed", "cancelled", "failed", "expired", "interrupted", "redirected"}


class Store:
    """API 和 Worker 共用的任务存储。每次操作独立打开连接。"""

    def __init__(self, path):
        """初始化数据库，并为旧版数据库补齐新增列。"""
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs(
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, version INTEGER NOT NULL,
                    checkpoint TEXT NOT NULL, deadline REAL NOT NULL, error TEXT NOT NULL DEFAULT '',
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    session_id TEXT, model TEXT, interrupt_requested_at REAL, redirect_id TEXT
                );
                CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    kind TEXT NOT NULL, created REAL NOT NULL, details TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS events_by_run ON events(run_id,id);
            """)
        # 在同一写事务内检查和添加列，避免两个进程启动时重复迁移。
        with self.connection(True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
            if "details" not in columns:
                db.execute("ALTER TABLE events ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
            run_columns = {row["name"] for row in db.execute("PRAGMA table_info(runs)")}
            if "cancel_requested" not in run_columns:
                db.execute("ALTER TABLE runs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            for column, kind in (("session_id", "TEXT"), ("model", "TEXT"),
                                 ("interrupt_requested_at", "REAL"), ("redirect_id", "TEXT")):
                if column not in run_columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} {kind}")
            db.execute("CREATE INDEX IF NOT EXISTS runs_session ON runs(session_id,status)")

    @contextmanager
    def connection(self, write=False):
        """提供一个短连接。`write=True` 时先取得写锁，正常退出后提交事务。"""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            # 若事务尚未提交，关闭连接时 SQLite 会回滚。
            db.close()

    @staticmethod
    def event(db, run_id, kind, details):
        """用调用方提供的连接追加一条事件，跟随其事务提交。"""
        db.execute("INSERT INTO events(run_id,kind,created,details) VALUES(?,?,?,?)",
                   (run_id, kind, time.time(), json.dumps(details)))

    def submit(self, prompt, *, session_id=None, model=None, **limits):
        """按步数、时间和 Token 限制创建待执行任务，返回任务 ID。"""
        run_id = uuid.uuid4().hex
        with self.connection(True) as db:
            # 配额检查和入队共用写事务，并发提交时也遵守同一个上限。
            if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running','approval','uncertain')").fetchone()[0] >= 64:
                raise QuotaExceeded("活跃任务已达到上限。")
            history = ()
            if session_id is not None:
                running = db.execute(
                    "SELECT 1 FROM runs WHERE session_id=? AND status IN ('queued','running','approval','uncertain')",
                    (session_id,),
                ).fetchone()
                if running:
                    raise Conflict("该会话已有任务正在执行或等待处理。")
                previous = db.execute(
                    """
                    SELECT r.checkpoint FROM runs r WHERE r.session_id=? AND r.status='completed'
                    ORDER BY (SELECT MAX(e.id) FROM events e WHERE e.run_id=r.id AND e.kind='completed') DESC,
                             r.rowid DESC LIMIT 1
                    """,
                    (session_id,),
                ).fetchone()
                if previous:
                    history = State.load(previous["checkpoint"]).messages
            state = State.start(prompt, history, **limits)
            db.execute(
                "INSERT INTO runs(id,status,version,checkpoint,deadline,session_id,model) VALUES(?,'queued',0,?,?,?,?)",
                (run_id, state.dump(), state.deadline, session_id, model),
            )
            self.event(db, run_id, "submitted", {"status": "queued"})
        return run_id

    @staticmethod
    def row(db, run_id):
        """在现有连接内查询任务行。任务不存在时抛出 KeyError。"""
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return row

    def snapshot(self, run_id):
        """读取包含检查点和版本号的任务快照，供 Worker 推进一步。"""
        with self.connection() as db:
            return self.row(db, run_id)

    def update(self, db, row, state, status, event, error=""):
        """在已有写事务中按旧版本更新检查点，并记录对应事件。"""
        changed = db.execute(
            "UPDATE runs SET checkpoint=?,status=?,deadline=?,version=version+1,error=? WHERE id=? AND version=?",
            (state.dump(), status, state.deadline, error, row["id"], row["version"]),
        )
        if not changed.rowcount:
            raise Conflict("任务状态已改变。")
        details = {"status": status, "phase": state.phase, "step": state.steps}
        call_id = None
        # 已处理的调用已经移出待办列表，其 ID 从刚写入的工具结果取得。
        if event in {"tool_completed", "tool_rejected", "denied", "manual_result"}:
            call_id = state.messages[-1].tool_call_id
        elif state.pending:
            call_id = state.pending[0].id
            if event == "tool_started":
                details["tool"] = state.pending[0].name
        if call_id:
            # 事件订阅用摘要关联同一次调用，详细参数留在任务快照中。
            details["call_ref"] = hashlib.sha256(call_id.encode()).hexdigest()[:16]
        self.event(db, row["id"], event, details)

    def save(self, row, state, status, event, error=""):
        """提交 Worker 的执行结果，并处理执行期间收到的取消请求。"""
        with self.connection(True) as db:
            current = self.row(db, row["id"])
            if current["version"] != row["version"]:
                raise Conflict("任务状态已改变。")
            # 副作用尚未核对时保留 uncertain，其余情况可记录结果后结束任务。
            if current["cancel_requested"] and status != "uncertain":
                self.update(db, current, state, "cancelled", event, error)
                if event != "cancelled":
                    self.event(db, row["id"], "cancelled", {"status": "cancelled"})
            elif current["interrupt_requested_at"] is not None and status == "running":
                self.update(db, current, state, status, event, error)
                self._interrupt_checkpoint(db, self.row(db, row["id"]), state, current["interrupt_requested_at"])
            else:
                self.update(db, current, state, status, event, error)

    def claim(self):
        """清理已超时的排队和待审批任务，再领取最早入队的任务。"""
        with self.connection(True) as db:
            for row in db.execute("SELECT * FROM runs WHERE status IN ('queued','approval') AND deadline<=?", (time.time(),)).fetchall():
                self.update(db, row, State.load(row["checkpoint"]), "expired", "expired", "任务已超时。")
            row = db.execute("SELECT * FROM runs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return None
            # 选中与标记为 running 在同一写事务内完成，防止重复领取。
            self.update(db, row, State.load(row["checkpoint"]), "running", "claimed")
            return row["id"]

    def recover(self, registry):
        """获得 Worker 独占锁后，按检查点恢复旧进程留下的运行中任务。

        可安全重放的工具重新入队。可能已产生副作用的调用等待人工核对。
        """
        with self.connection(True) as db:
            for row in db.execute("SELECT * FROM runs WHERE status='running'").fetchall():
                state = State.load(row["checkpoint"])
                status = "queued"
                if state.phase == "invoking":
                    if state.invocation_replay_safe is True and registry.replay_safe(state.pending[0]):
                        state.phase = "tool"
                    else:
                        status = state.phase = "uncertain"
                elif state.phase == "request":
                    # 上次请求可能已发出，重新调度时保留其预算预留。
                    state.phase = "model"
                if row["cancel_requested"] and status != "uncertain":
                    status = "cancelled"
                if status == "queued" and row["interrupt_requested_at"] is not None:
                    self._interrupt_checkpoint(db, row, state, row["interrupt_requested_at"])
                else:
                    self.update(db, row, state, status, "recovered_" + status)

    def decision(self, run_id, binding, allow):
        """核对审批标识和截止时间，再批准调用或将拒绝结果写入消息。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            state = State.load(row["checkpoint"])
            if row["status"] != "approval" or state.binding() != binding:
                raise Conflict("审批与当前待执行调用不匹配。")
            if time.time() >= state.deadline:
                raise Conflict("审批已过期。")
            if allow:
                state.approved = binding
                state.phase = "tool"
            else:
                state.finish_call(ToolResult(state.pending[0].id, "用户拒绝了工具调用。", False))
            self.update(db, row, state, "queued", "approved" if allow else "denied")

    def resume(self, run_id, binding, result, success):
        """记录人工核对的工具结果，再按取消标记决定入队或结束。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            state = State.load(row["checkpoint"])
            if row["status"] != "uncertain" or state.binding() != binding:
                raise Conflict("待核对调用已改变。")
            state.finish_call(ToolResult(state.pending[0].id, result, success))
            status = "cancelled" if row["cancel_requested"] else "queued"
            self.update(db, row, state, status, "manual_result")
            if status == "cancelled":
                self.event(db, run_id, "cancelled", {"status": "cancelled"})
            elif row["interrupt_requested_at"] is not None:
                self._interrupt_checkpoint(db, self.row(db, run_id), state, row["interrupt_requested_at"])

    def _interrupt_checkpoint(self, db, row, state, requested_at):
        state.interrupt(requested_at)
        self.update(db, row, state, "interrupted", "interrupted")
        db.execute("UPDATE runs SET interrupt_requested_at=NULL WHERE id=?", (row["id"],))

    def interrupt(self, run_id):
        """冻结任务的检查点。遇到无法安全重试的工具时，先等结果或人工核对。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            while row["redirect_id"]:
                row = self.row(db, row["redirect_id"])
            if row["status"] in TERMINAL or row["cancel_requested"] or row["interrupt_requested_at"] is not None:
                return row["id"]
            state = State.load(row["checkpoint"])
            requested_at = time.time()
            if row["status"] == "uncertain" or (
                state.phase == "invoking" and state.invocation_replay_safe is not True
            ):
                db.execute("UPDATE runs SET interrupt_requested_at=? WHERE id=?", (requested_at, row["id"]))
                self.event(db, row["id"], "interrupt_requested", {"status": row["status"]})
            else:
                self._interrupt_checkpoint(db, row, state, requested_at)
            return row["id"]

    def interrupted_tasks(self, session_id):
        """提供本会话可恢复任务的目标摘要和最近保存的执行进度。"""
        with self.connection() as db:
            rows = db.execute(
                "SELECT id,checkpoint FROM runs WHERE session_id=? AND status='interrupted' ORDER BY rowid DESC LIMIT 10",
                (session_id,),
            ).fetchall()
        tasks = []
        for row in rows:
            state = State.load(row["checkpoint"])
            if state.can_continue:
                prompt = state.messages[state.history_size]
                tasks.append({"run_id": row["id"], "prompt": prompt.text[:500], "steps": state.steps,
                              "tool_results": sum(isinstance(m, ToolResult) for m in state.messages[state.history_size:])})
        return tasks

    def continue_run(self, current_id, target_id):
        """原子地结束发起恢复的这一轮，并让同一会话的旧任务重新入队。"""
        with self.connection(True) as db:
            current = self.row(db, current_id)
            target = db.execute("SELECT * FROM runs WHERE id=? AND session_id=?", (target_id, current["session_id"])).fetchone()
            if target is None or target["status"] != "interrupted":
                raise Conflict("本会话中没有这条可恢复任务。")
            if current["status"] != "running" or current["cancel_requested"] or current["interrupt_requested_at"] is not None:
                raise Conflict("当前任务已停止。")
            state = State.load(target["checkpoint"])
            if not state.can_continue:
                raise Conflict("原任务的执行预算已耗尽。")
            dispatch = State.load(current["checkpoint"])
            if dispatch.phase != "invoking" or not dispatch.pending:
                raise Conflict("当前任务没有待处理的恢复调用。")
            state.continue_with(dispatch.messages[:dispatch.history_size])
            dispatch.finish_call(ToolResult(dispatch.pending[0].id, "原任务已重新入队。", True))
            # 两条状态与事件一同提交，并阻止原执行线程写回旧检查点。
            self.update(db, current, dispatch, "redirected", "redirected")
            db.execute("UPDATE runs SET redirect_id=? WHERE id=?", (target_id, current_id))
            self.update(db, target, state, "queued", "resumed")

    def cancel(self, run_id):
        """请求取消任务。重复请求可安全忽略，未确认的副作用仍须核对。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            if row["status"] in TERMINAL or row["cancel_requested"]:
                return
            state = State.load(row["checkpoint"])
            if row["status"] == "uncertain" or (
                state.phase == "invoking" and state.invocation_replay_safe is not True
            ):
                # 此处不递增版本，让正在执行的 Worker 仍能提交该调用的结果。
                db.execute("UPDATE runs SET cancel_requested=1 WHERE id=?", (run_id,))
                self.event(db, run_id, "cancel_requested", {"status": row["status"]})
            else:
                self.update(db, row, state, "cancelled", "cancelled")

    def events(self, run_id, after):
        """按 ID 升序读取指定游标之后的事件，每批最多返回 100 条。"""
        with self.connection() as db:
            rows = db.execute("SELECT id,kind,created,details FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT 100",
                              (run_id, after))
            return [{**dict(row), "details": json.loads(row["details"])} for row in rows]

    def status(self, run_id):
        """读取任务状态。SSE 轮询时可省去查询和解析整个检查点。"""
        with self.connection() as db:
            row = db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            return row["status"]

    def public(self, run_id):
        """返回 API 查询所需的数据，待审批或待核对时附上当前调用。"""
        row = self.snapshot(run_id)
        state = State.load(row["checkpoint"])
        data = {"run_id": run_id, "status": row["status"], "steps": state.steps,
                "cancel_requested": bool(row["cancel_requested"]),
                "interrupt_requested": row["interrupt_requested_at"] is not None,
                "charged_tokens": state.tokens, "reported_tokens": state.actual_tokens,
                "answer": state.answer, "error": row["error"]}
        if row["redirect_id"]:
            with self.connection() as db:
                event = db.execute(
                    "SELECT MAX(id) FROM events WHERE run_id=? AND kind='redirected'", (run_id,)
                ).fetchone()
            data.update(resumed_run_id=row["redirect_id"], resume_after=event[0])
        if row["status"] in {"approval", "uncertain"}:
            call = state.pending[0]
            data["pending"] = {"binding": state.binding(), "id": call.id, "tool": call.name,
                               "arguments": call.arguments}
        return data
