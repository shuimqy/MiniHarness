"""一次沙箱调用的持久化状态机，与任务状态和任务重放分离。"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from .ledger import PermissionLedger


class Phase(StrEnum):
    PREPARING = "PREPARING"
    READY = "READY"
    RUNNING = "RUNNING"
    CLEANING = "CLEANING"
    CLOSED = "CLOSED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


_NEXT = {
    Phase.PREPARING: {Phase.READY, Phase.CLEANING},
    Phase.READY: {Phase.RUNNING, Phase.CLEANING},
    Phase.RUNNING: {Phase.CLEANING},
    Phase.CLEANING: {Phase.CLOSED, Phase.RECOVERY_REQUIRED},
    Phase.RECOVERY_REQUIRED: {Phase.CLEANING},
    Phase.CLOSED: set(),
}


@dataclass
class SandboxSession:
    ledger: PermissionLedger
    id: str
    phase: Phase

    def __post_init__(self):
        if uuid.UUID(self.id).hex != self.id:
            raise ValueError("沙箱身份无效。")

    @classmethod
    def create(cls, ledger):
        obj = cls(ledger, uuid.uuid4().hex, Phase.PREPARING)
        ledger.db.execute("INSERT INTO sessions(id,phase) VALUES(?,?)", (obj.id, obj.phase))
        return obj

    @property
    def profile(self):
        return "MiniHarness." + self.id

    @property
    def scratch(self):
        return self.ledger.home / self.id

    def move(self, target: Phase, error=None):
        if target not in _NEXT[self.phase]:
            raise RuntimeError(f"非法沙箱状态变化 {self.phase} -> {target}")
        if target == Phase.CLOSED and self.ledger.pending(self.id):
            raise RuntimeError("仍有未撤销的文件授权。")
        changed = self.ledger.db.execute(
            "UPDATE sessions SET phase=?,error=?,updated=unixepoch() WHERE id=? AND phase=?",
            (target, error, self.id, self.phase),
        )
        if changed.rowcount != 1:
            raise RuntimeError("沙箱会话状态已改变。")
        self.phase = target
