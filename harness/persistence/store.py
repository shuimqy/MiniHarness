"""使用 SQLite 保存任务状态、执行检查点和事件。

`runs` 保存任务的最新快照，供 Worker 继续执行。`events` 按递增 ID
记录任务变化，供 API 查询和 SSE 补发。每次状态变更与对应事件一同提交。
"""

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from harness.context.compaction import Summary
from harness.context.messages import system_prefix
from harness.core.protocols import Message, ToolResult, decode_message
from harness.observability.events import event_details
from harness.recovery import checkpoint
from harness.persistence.errors import Conflict, QuotaExceeded
from harness.persistence.session_history import SessionHistory
from harness.runtime.state import State
from harness.security.policy import Decision

# 等待审批或人工核对的任务还可能继续，事件订阅应保持打开。
TERMINAL = {"completed", "cancelled", "failed", "expired", "interrupted", "redirected"}


class Store:
    """API 和 Worker 共用的任务存储。每次操作独立打开连接。"""

    def __init__(self, path, *, workspace=None):
        """初始化数据库，并为旧版数据库补齐新增列。"""
        self.path = Path(path).resolve()
        self.workspace = os.path.normcase(str(Path(workspace or '.').resolve()))
        self.history = SessionHistory(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs(
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, version INTEGER NOT NULL,
                    checkpoint TEXT, deadline REAL NOT NULL, error TEXT NOT NULL DEFAULT '',
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    session_id TEXT, model TEXT, interrupt_requested_at REAL, redirect_id TEXT
                );
                CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
                CREATE TABLE IF NOT EXISTS session_permissions(
                    workspace TEXT NOT NULL, session_id TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('read-only','ask','auto')),
                    PRIMARY KEY(workspace,session_id)
                );
                CREATE TABLE IF NOT EXISTS session_history(
                    session_id TEXT PRIMARY KEY, end_offset INTEGER NOT NULL
                );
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
                                 ("interrupt_requested_at", "REAL"), ("redirect_id", "TEXT"),
                                 ("history_end", "INTEGER"), ("completed_end", "INTEGER"),
                                 ("prompt_title", "TEXT"), ("completed_start", "INTEGER"),
                                 ("steps", "INTEGER"), ("charged_tokens", "INTEGER"),
                                 ("reported_tokens", "INTEGER"), ("parent_run_id", "TEXT")):
                if column not in run_columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} {kind}")
            if "workspace" not in run_columns:
                db.execute("ALTER TABLE runs ADD COLUMN workspace TEXT")
                db.execute("UPDATE runs SET workspace=?", (self.workspace,))
            db.execute("CREATE INDEX IF NOT EXISTS runs_workspace ON runs(workspace,session_id)")
            db.execute("CREATE INDEX IF NOT EXISTS runs_session ON runs(session_id,status)")

            checkpoint_column = next(c for c in db.execute("PRAGMA table_info(runs)") if c["name"] == "checkpoint")
            if checkpoint_column["notnull"]:
                db.execute("ALTER TABLE runs RENAME COLUMN checkpoint TO old_checkpoint")
                db.execute("ALTER TABLE runs ADD COLUMN checkpoint TEXT")
                db.execute("UPDATE runs SET checkpoint=old_checkpoint")
                db.execute("ALTER TABLE runs DROP COLUMN old_checkpoint")
            if "completed_start" not in run_columns:
                self._release_archived_checkpoints(db)

    def _release_archived_checkpoints(self, db):
        """升级时按已提交的 JSONL 记录核实归档，只释放能取回原答复的已完成任务。"""
        for head in db.execute("SELECT session_id,end_offset FROM session_history"):
            try:
                for start, end, record in self.history.records(head["session_id"], head["end_offset"]):
                    row = db.execute("""SELECT * FROM runs WHERE id=? AND session_id=?
                                       AND status='completed' AND checkpoint IS NOT NULL""",
                                     (record["run_id"], head["session_id"])).fetchone()
                    if row is None:
                        continue
                    state = State.load(row["checkpoint"])
                    messages = record["messages"]
                    if not messages or messages[-1].get("role") != "assistant" or messages[-1]["text"] != state.answer:
                        continue
                    title = row["prompt_title"]
                    if title is None:
                        title = state.messages[state.history_size].text[:80]
                    self._finish_archive(db, row["id"], state, title, start, end)
            except FileNotFoundError:
                # 分开复制数据库和会话目录的旧备份可能尚未带上 JSONL。
                continue

    @staticmethod
    def _finish_archive(db, run_id, state, title, start, end):
        """将执行快照替换为状态查询所需的统计、标题和归档位置。"""
        db.execute("""UPDATE runs SET checkpoint=NULL,prompt_title=?,completed_start=?,completed_end=?,
                       steps=?,charged_tokens=?,reported_tokens=? WHERE id=?""",
                   (title, start, end, state.steps, state.tokens, state.actual_tokens, run_id))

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

    def session_permission(self, session_id, *, change=None, default=None):
        """按工作区和会话保存偏好。权限切换与撤销旧批准在同一写事务中完成。"""
        with self.connection(write=change is not None) as db:
            owner = db.execute("SELECT workspace FROM runs WHERE session_id=? LIMIT 1", (session_id,)).fetchone()
            if owner and owner["workspace"] != self.workspace:
                raise Conflict("该会话属于其他工作区。")
            key = (self.workspace, session_id)
            saved = db.execute("SELECT mode FROM session_permissions WHERE workspace=? AND session_id=?", key).fetchone()
            current = saved["mode"] if saved else default
            if change is None or current == change:
                return current
            rows = db.execute("""SELECT * FROM runs WHERE workspace=? AND session_id=?
                                AND status IN ('queued','running','approval','interrupted')""", key).fetchall()
            for row in rows:
                state = State.load(row["checkpoint"])
                if row["status"] == "running":
                    if state.phase in {"tool", "invoking"}:
                        raise Conflict("工具正在执行，请稍后切换权限。")
                    continue
                if row["status"] == "approval" or state.approved:
                    state = self._load_state(row)
                    # 提高权限也不能追认已弹出的请求。
                    state.finish_call(ToolResult(state.pending[0].id, "会话权限已切换，本次调用已取消。", False))
                    status = "interrupted" if row["status"] == "interrupted" else "queued"
                    self.update(db, row, state, status, "permission_changed")
            db.execute("INSERT OR REPLACE INTO session_permissions(workspace,session_id,mode) VALUES(?,?,?)",
                       (*key, change))
            return change

    def _history_end(self, db, session_id):
        """首次续聊时从旧数据库最后完成的检查点导入该会话。"""
        head = db.execute("SELECT end_offset FROM session_history WHERE session_id=?", (session_id,)).fetchone()
        if head:
            return head["end_offset"]
        previous = db.execute(
            """SELECT r.id,r.checkpoint FROM runs r WHERE r.session_id=? AND r.status='completed'
               ORDER BY (SELECT MAX(e.id) FROM events e WHERE e.run_id=r.id AND e.kind='completed') DESC,
                        r.rowid DESC LIMIT 1""",
            (session_id,),
        ).fetchone()
        if previous:
            state = State.load(previous["checkpoint"])
            end = self._append_history(db, session_id, previous["id"], state, 0)
            last = state.messages[-1]
            if isinstance(last, Message) and last.role == "assistant" and last.text == state.answer:
                self._finish_archive(db, previous["id"], state, state.messages[state.history_size].text[:80], 0, end)
            return end
        return 0

    def _append_history(self, db, session_id, run_id, state, end):
        """先刷盘，再随任务事务提交新游标。回滚留下的尾部会在重试时覆盖。"""
        end = self.history.append(session_id, run_id, state, end)
        db.execute("INSERT OR REPLACE INTO session_history(session_id,end_offset) VALUES(?,?)", (session_id, end))
        return end

    def _branch_context(self, session_id, parent):
        """沿父任务回溯已提交的轮次。旧线性会话只读到所选轮次结束处。"""
        history = []
        summary = None
        segments = []
        with self.connection() as db:
            while parent:
                row = db.execute("""
                    SELECT id, parent_run_id, completed_start, completed_end FROM runs
                    WHERE id=? AND session_id=? AND workspace=? AND status='completed'
                """, (parent, session_id, self.workspace)).fetchone()
                if not row or row["completed_end"] is None:
                    raise Conflict("只能从当前画布已完成的对话继续。")
                if row["parent_run_id"] is None:
                    history, summary = self.history.read_context(session_id, row["completed_end"])
                    break
                segments.append(row)
                parent = row["parent_run_id"]
        for row in reversed(segments):
            record = self.history.turn_record(session_id, row)
            history.extend(decode_message(item) for item in record["messages"])
            if "compaction" in record:
                summary = Summary(**record["compaction"])
        return history, summary

    def submit(self, prompt, *, session_id=None, model=None, parent_run_id=None, **limits):
        """按步数、时间和 Token 限制创建待执行任务，返回任务 ID。"""
        run_id = uuid.uuid4().hex
        with self.connection(True) as db:
            # 配额检查和入队共用写事务，并发提交时也遵守同一个上限。
            if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running','approval','uncertain')").fetchone()[0] >= 64:
                raise QuotaExceeded("活跃任务已达到上限。")
            end = None
            history, summary = (), None
            if parent_run_id is not None and not session_id:
                raise Conflict("画布对话需要会话 ID。")
            if session_id is not None:
                owner = db.execute("SELECT workspace FROM runs WHERE session_id=? LIMIT 1", (session_id,)).fetchone()
                if owner and owner["workspace"] != self.workspace:
                    raise Conflict("该会话属于其他工作区。")
                running = db.execute(
                    "SELECT 1 FROM runs WHERE session_id=? AND status IN ('queued','running','approval','uncertain')",
                    (session_id,),
                ).fetchone()
                if running:
                    raise Conflict("该会话已有任务正在执行或等待处理。")
                end = self._history_end(db, session_id)
                if parent_run_id is None and end:
                    latest = db.execute(
                        "SELECT id,parent_run_id FROM runs WHERE session_id=? AND completed_end=?",
                        (session_id, end),
                    ).fetchone()
                    if latest and latest["parent_run_id"] is not None:
                        parent_run_id = latest["id"]
                history, summary = (self.history.read_context(session_id, end) if parent_run_id is None
                                    else self._branch_context(session_id, parent_run_id))
            state = State.start(prompt, history, summary=summary, **limits)
            db.execute(
                """INSERT INTO runs(id,status,version,checkpoint,deadline,session_id,model,history_end,workspace,parent_run_id)
                   VALUES(?,'queued',0,?,?,?,?,?,?,?)""",
                (run_id, self._dump_state(state, end), state.deadline, session_id, model, end, self.workspace, parent_run_id),
            )
            self.event(db, run_id, "submitted", {"status": "queued"})
        return run_id

    def list_sessions(self, offset):
        """按最近活动列出工作区内已提交过任务的会话，包括仅有中断任务的会话。"""
        with self.connection() as db:
            rows = db.execute("""
                WITH sessions AS (
                    SELECT session_id, MIN(rowid) AS first_row FROM runs
                    WHERE workspace=? AND session_id IS NOT NULL GROUP BY session_id
                ), activity AS (
                    SELECT r.session_id, MAX(e.id) AS last_event FROM sessions s
                    JOIN runs r ON r.session_id=s.session_id JOIN events e ON e.run_id=r.id
                    GROUP BY r.session_id
                )
                SELECT s.session_id, e.created AS updated_at, recent.status,
                       coalesce(first.prompt_title, substr(json_extract(first.checkpoint, '$.messages[' ||
                           coalesce(json_extract(first.checkpoint,'$.history_size'),0) || '].text'),1,80)) AS title
                FROM sessions s JOIN runs first ON first.rowid=s.first_row
                JOIN activity a ON a.session_id=s.session_id JOIN events e ON e.id=a.last_event
                JOIN runs recent ON recent.id=e.run_id ORDER BY e.id DESC LIMIT 21 OFFSET ?
            """, (self.workspace, offset)).fetchall()
        return {"sessions": [dict(row) for row in rows[:20]],
                "next_offset": offset + 20 if len(rows) > 20 else None}

    def turn_page(self, session_id, before=None):
        """按最近活动分页，恢复较早任务后也能在首页看到它的审批请求。"""
        turns = []
        size = 0
        with self.connection() as db:
            rows = db.execute("""
                WITH activity AS (
                    SELECT run_id, MAX(events.id) AS cursor FROM events
                    JOIN runs ON runs.id=events.run_id WHERE workspace=? AND session_id=?
                    GROUP BY run_id
                )
                SELECT cursor, runs.* FROM activity JOIN runs ON runs.id=activity.run_id
                WHERE (? IS NULL OR cursor < ?) ORDER BY cursor DESC LIMIT 21
            """, (self.workspace, session_id, before, before))
            for row in rows:
                if len(turns) == 20:
                    return {"turns": turns, "before": turns[-1]["cursor"]}
                if row["checkpoint"] is None:
                    messages = self.history.turn_record(session_id, row)["messages"]
                    tokens = row["reported_tokens"]
                else:
                    state = State.load(row["checkpoint"])
                    messages = [asdict(item) for item in state.messages[state.history_size:]]
                    tokens = state.actual_tokens
                turn = dict(cursor=row["cursor"], run_id=row["id"], status=row["status"],
                            parent=row["parent_run_id"], archive_end=row["completed_end"],
                            messages=messages, error=row["error"], tokens=tokens, target=row["redirect_id"])
                size += len(json.dumps(turn, ensure_ascii=False).encode())
                if turns and size > 1500000:
                    return {"turns": turns, "before": turns[-1]["cursor"]}
                turns.append(turn)
        return {"turns": turns, "before": None}

    def session_preview(self, session_id):
        """从已提交历史中取最近对话预览，并附上最近尚未完成的任务。"""
        with self.connection(True) as db:
            latest = db.execute(
                "SELECT id,status,checkpoint FROM runs WHERE workspace=? AND session_id=? ORDER BY rowid DESC LIMIT 1",
                (self.workspace, session_id),
            ).fetchone()
            if latest is None:
                raise KeyError(session_id)
            messages = self.history.read(session_id, self._history_end(db, session_id))
            visible = [m for m in messages if getattr(m, "role", None) in {"user", "assistant"} and m.text]
            preview = [{"role": m.role, "text": m.text[:4000], "truncated": len(m.text) > 4000}
                       for m in visible[-20:]]
            task = None
            if latest["status"] not in {"completed", "redirected"}:
                state = State.load(latest["checkpoint"])
                task = {"run_id": latest["id"], "status": latest["status"],
                        "prompt": state.messages[state.history_size].text[:4000]}
        return {"messages": preview, "has_earlier": len(visible) > 20, "latest_task": task}

    @staticmethod
    def row(db, run_id):
        """在现有连接内查询任务行。任务不存在时抛出 KeyError。"""
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return row

    @staticmethod
    def _dump_state(state, end):
        """保留本轮的系统前缀和任务消息。旧格式以及无历史的任务可直接保存。"""
        if not end:
            return state.dump()
        prefix = system_prefix(state.messages)
        messages = state.messages[:prefix] + state.messages[state.history_size:]
        return replace(state, messages=messages, history_size=prefix).dump()

    def _load_state(self, row):
        """按任务绑定的字节位置重建执行时的消息顺序及请求窗口。"""
        if row["checkpoint"] is None:
            raise Conflict("任务已归档，执行检查点已释放。")
        state = State.load(row["checkpoint"])
        if row["completed_end"] is not None:
            # 完成时保留了原始 history_size，因此补回消息即可恢复原快照。
            state.messages = self.history.read(row["session_id"], row["completed_end"])
        elif row["history_end"]:
            history = (self.history.read(row["session_id"], row["history_end"])
                       if row["parent_run_id"] is None else self._branch_context(row["session_id"], row["parent_run_id"])[0])
            prefix = state.history_size
            previous = history[system_prefix(history):]
            state.messages[prefix:prefix] = previous
            state.history_size += len(previous)
        return state

    def snapshot(self, run_id):
        """读取任务快照；已释放执行状态的完成任务返回空检查点。"""
        with self.connection() as db:
            row = self.row(db, run_id)
            if row["checkpoint"] is not None and (row["history_end"] or row["completed_end"] is not None):
                return {**row, "checkpoint": self._load_state(row).dump()}
            return row

    def execution_state(self, run_id):
        """一次读取同一版本的任务行和内存状态，供 Worker 连续执行。"""
        with self.connection() as db:
            row = self.row(db, run_id)
        return row, self._load_state(row)

    def execution_control(self, run_id, version):
        """每步核对执行权和停止标记。版本或状态改变后，旧执行者退出。"""
        with self.connection() as db:
            return db.execute(
                """SELECT id,version,cancel_requested,interrupt_requested_at FROM runs
                   WHERE id=? AND version=? AND status='running'""",
                (run_id, version),
            ).fetchone()

    def update(self, db, row, state, status, event, error=""):
        """在已有写事务中按旧版本更新检查点，并记录对应事件。"""
        archive = status == "completed" and row["session_id"] is not None
        stored = None if archive else self._dump_state(state, row["history_end"])
        changed = db.execute(
            """UPDATE runs SET checkpoint=?,history_end=?,status=?,deadline=?,
               version=version+1,error=? WHERE id=? AND version=?""",
            (stored, row["history_end"], status, state.deadline, error, row["id"], row["version"]),
        )
        if not changed.rowcount:
            raise Conflict("任务状态已改变。")
        if archive:
            session_id = row["session_id"]
            head = db.execute("SELECT end_offset FROM session_history WHERE session_id=?", (session_id,)).fetchone()
            start = head["end_offset"] if head else 0
            end = self._append_history(db, session_id, row["id"], state, start)
            self._finish_archive(db, row["id"], state, state.messages[state.history_size].text[:80], start, end)
        self.event(db, row["id"], event, event_details(state, status, event))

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
            for row in db.execute("SELECT * FROM runs WHERE workspace=? AND status IN ('queued','approval') AND deadline<=?", (self.workspace, time.time())).fetchall():
                self.update(db, row, self._load_state(row), "expired", "expired", "任务已超时。")
            row = db.execute("SELECT * FROM runs WHERE workspace=? AND status='queued' ORDER BY rowid LIMIT 1", (self.workspace,)).fetchone()
            if row is None:
                return None
            # 选中与标记为 running 在同一写事务内完成，防止重复领取。
            db.execute("UPDATE runs SET status='running',version=version+1 WHERE id=?", (row["id"],))
            details = event_details(State.load(row["checkpoint"]), "running", "claimed")
            self.event(db, row["id"], "claimed", details)
            return row["id"]

    def recover(self, registry):
        """获得 Worker 独占锁后，按检查点恢复旧进程留下的运行中任务。

        可安全重放的工具重新入队。可能已产生副作用的调用等待人工核对。
        """
        with self.connection(True) as db:
            for row in db.execute("SELECT * FROM runs WHERE workspace=? AND status IN ('running','approval')", (self.workspace,)).fetchall():
                state = self._load_state(row)
                if row["status"] == "approval":
                    # 服务可能以更低权限重启，让执行端按新策略拒绝原待审批调用。
                    if registry.permission(state.pending[0]) == Decision.DENY:
                        state.phase = "tool"
                        self.update(db, row, state, "queued", "permission_changed")
                    continue
                status = checkpoint.recover_after_restart(
                    state, registry.replay_safe, cancel_requested=bool(row["cancel_requested"]),
                )
                if status == "queued" and row["interrupt_requested_at"] is not None:
                    self._interrupt_checkpoint(db, row, state, row["interrupt_requested_at"])
                else:
                    self.update(db, row, state, status, "recovered_" + status)

    def decision(self, run_id, binding, allow):
        """核对审批标识和截止时间，再批准调用或将拒绝结果写入消息。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            state = self._load_state(row)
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
            state = self._load_state(row)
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
        checkpoint.freeze_checkpoint(state, requested_at)
        self.update(db, row, state, "interrupted", "interrupted")
        db.execute("UPDATE runs SET interrupt_requested_at=NULL WHERE id=?", (row["id"],))

    def interrupt_active(self):
        """桌面端关闭独占服务时冻结工作区任务，保留待人工核对的调用。"""
        with self.connection() as db:
            rows = db.execute(
                "SELECT id FROM runs WHERE workspace=? AND status IN ('queued','running','approval')",
                (self.workspace,),
            ).fetchall()
        for row in rows:
            self.interrupt(row["id"])

    def interrupt(self, run_id):
        """冻结任务的检查点。遇到无法安全重试的工具时，先等结果或人工核对。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            while row["redirect_id"]:
                row = self.row(db, row["redirect_id"])
            if row["status"] in TERMINAL or row["cancel_requested"] or row["interrupt_requested_at"] is not None:
                return row["id"]
            state = self._load_state(row)
            requested_at = time.time()
            if row["status"] == "uncertain" or checkpoint.has_unconfirmed_effect(state):
                db.execute("UPDATE runs SET interrupt_requested_at=? WHERE id=?", (requested_at, row["id"]))
                self.event(db, row["id"], "interrupt_requested", {"status": row["status"]})
            else:
                self._interrupt_checkpoint(db, row, state, requested_at)
            return row["id"]

    def interrupted_tasks(self, session_id, parent_run_id=None):
        """仅向模型展示从同一对话位置发起的可恢复任务。"""
        with self.connection() as db:
            rows = db.execute(
                """SELECT id,checkpoint FROM runs WHERE session_id=? AND parent_run_id IS ?
                   AND status='interrupted' ORDER BY rowid DESC LIMIT 10""",
                (session_id, parent_run_id),
            ).fetchall()
        tasks = []
        for row in rows:
            state = State.load(row["checkpoint"])
            if checkpoint.can_continue(state):
                prompt = state.messages[state.history_size]
                tasks.append({"run_id": row["id"], "prompt": prompt.text[:500], "steps": state.steps,
                              "tool_results": sum(isinstance(m, ToolResult) for m in state.messages[state.history_size:])})
        return tasks

    def resume_interrupted(self, run_id):
        """用户明确选定中断任务时，在同一事务内核对会话并恢复原任务。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            session = row["session_id"]
            if row["workspace"] != self.workspace or not session or row["status"] != "interrupted":
                raise Conflict("当前工作区没有这条可恢复任务。")
            active = db.execute(
                "SELECT 1 FROM runs WHERE session_id=? AND status IN ('queued','running','approval','uncertain')",
                (session,),
            ).fetchone()
            if active:
                raise Conflict("该会话已有任务正在执行或等待处理。")
            if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running','approval','uncertain')").fetchone()[0] >= 64:
                raise QuotaExceeded("活跃任务已达到上限。")
            state = self._load_state(row)
            if not checkpoint.can_continue(state):
                raise Conflict("原任务的执行预算已耗尽。")
            end = self._history_end(db, session)
            history, summary = (self.history.read_context(session, end) if row["parent_run_id"] is None
                                else (state.messages[:state.history_size], None))
            checkpoint.restore_checkpoint(state, history, summary)
            self.update(db, {**row, "history_end": end}, state, "queued", "resumed")

    def continue_run(self, current_id, target_id):
        """原子地结束发起恢复的这一轮，并让同一会话的旧任务重新入队。"""
        with self.connection(True) as db:
            current = self.row(db, current_id)
            target = db.execute("SELECT * FROM runs WHERE id=? AND session_id=?", (target_id, current["session_id"])).fetchone()
            if (target is None or target["status"] != "interrupted"
                    or target["parent_run_id"] != current["parent_run_id"]):
                raise Conflict("本会话中没有这条可恢复任务。")
            if current["status"] != "running" or current["cancel_requested"] or current["interrupt_requested_at"] is not None:
                raise Conflict("当前任务已停止。")
            state = self._load_state(target)
            if not checkpoint.can_continue(state):
                raise Conflict("原任务的执行预算已耗尽。")
            dispatch = self._load_state(current)
            if dispatch.phase != "invoking" or not dispatch.pending:
                raise Conflict("当前任务没有待处理的恢复调用。")
            history = (dispatch.messages[:dispatch.history_size] if target["parent_run_id"] is None
                       else state.messages[:state.history_size])
            checkpoint.restore_checkpoint(state, history, dispatch.summary)
            dispatch.finish_call(ToolResult(dispatch.pending[0].id, "原任务已重新入队。", True))
            # 两条状态与事件一同提交，并阻止原执行线程写回旧检查点。
            self.update(db, current, dispatch, "redirected", "redirected")
            db.execute("UPDATE runs SET redirect_id=? WHERE id=?", (target_id, current_id))
            self.update(db, {**target, "history_end": current["history_end"]}, state, "queued", "resumed")

    def cancel(self, run_id):
        """请求取消任务。重复请求可安全忽略，未确认的副作用仍须核对。"""
        with self.connection(True) as db:
            row = self.row(db, run_id)
            if row["status"] in TERMINAL or row["cancel_requested"]:
                return
            state = self._load_state(row)
            if row["status"] == "uncertain" or checkpoint.has_unconfirmed_effect(state):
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
        with self.connection() as db:
            row = self.row(db, run_id)
        data = {"run_id": run_id, "status": row["status"], "error": row["error"],
                "cancel_requested": bool(row["cancel_requested"]),
                "interrupt_requested": row["interrupt_requested_at"] is not None}
        if row["checkpoint"] is None:
            return {**data, "steps": row["steps"], "charged_tokens": row["charged_tokens"],
                    "reported_tokens": row["reported_tokens"], "answer": self.history.answer(row)}
        state = State.load(row["checkpoint"])
        data.update(steps=state.steps, charged_tokens=state.tokens, reported_tokens=state.actual_tokens,
                    answer=state.answer)
        if row["redirect_id"]:
            with self.connection() as db:
                event = db.execute(
                    "SELECT MAX(id) FROM events WHERE run_id=? AND kind='redirected'", (run_id,)
                ).fetchone()
            data.update(resumed_run_id=row["redirect_id"], resume_after=event[0])
        if row["status"] in {"approval", "uncertain"}:
            state = self._load_state(row)
            call = state.pending[0]
            data["pending"] = {"binding": state.binding(), "id": call.id, "tool": call.name,
                               "arguments": call.arguments}
            if state.edit_preview is not None:
                data["pending"]["preview"] = state.edit_preview
        return data
