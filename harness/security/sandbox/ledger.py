"""沙箱独立账本。每次状态变化单独提交，不与 Windows 操作共用未提交事务。"""

import os
import sqlite3
from contextlib import contextmanager, closing
from pathlib import Path

from . import SandboxUnavailable


class PermissionLedger:
    def __init__(self, db, home):
        self.db = db
        self.home = home
        db.row_factory = sqlite3.Row
        db.executescript("""
            PRAGMA synchronous=FULL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS sessions(
                id TEXT PRIMARY KEY, phase TEXT NOT NULL, sid TEXT,
                scratch_id TEXT, error TEXT, updated INTEGER NOT NULL DEFAULT(unixepoch())
            );
            CREATE TABLE IF NOT EXISTS grants(
                session TEXT REFERENCES sessions(id) ON DELETE CASCADE,
                path TEXT NOT NULL, file_id TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(session, path)
            );
        """)
        # 已结束会话保留最近 128 条供排查，不裁剪待恢复的记录。
        db.execute("""DELETE FROM sessions WHERE id IN (
            SELECT id FROM sessions WHERE phase='CLOSED' ORDER BY rowid DESC LIMIT -1 OFFSET 128)""")

    @classmethod
    @contextmanager
    def locked(cls, home: Path):
        """整个执行周期持有跨进程锁。进程崩溃后操作系统自动释放。"""
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (home / "owner.lock").open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SandboxUnavailable("本机沙箱正在使用或无法取得锁。") from exc
            with closing(sqlite3.connect(home / "ledger.sqlite3", isolation_level=None)) as db:
                yield cls(db, home)

    def unfinished(self):
        return self.db.execute("SELECT * FROM sessions WHERE phase!='CLOSED'").fetchall()

    def pending(self, session):
        return self.db.execute(
            "SELECT * FROM grants WHERE session=? AND status!='REVOKED'", (session,)
        ).fetchall()

    def intent(self, session, path, file_id):
        self.db.execute("INSERT INTO grants VALUES(?,?,?,'PENDING')", (session, str(path), file_id))

    def mark(self, session, path, status):
        allowed = {"GRANTED": ("PENDING",), "REVOKING": ("PENDING", "GRANTED", "REVOKING"),
                   "REVOKED": ("REVOKING",)}
        previous = allowed[status]
        params = ",".join("?" for _ in previous)
        changed = self.db.execute(
            f"UPDATE grants SET status=? WHERE session=? AND path=? AND status IN ({params})",
            (status, session, str(path), *previous),
        )
        if changed.rowcount != 1:
            raise RuntimeError("授权状态不匹配。")
