"""领取、运行和恢复后台任务，按步骤保存检查点。"""

import os
from contextlib import contextmanager

from harness.core.protocols import Model
from harness.persistence.errors import Conflict
from harness.runtime.engine import advance
from harness.runtime.errors import BudgetExceeded, StepLimitExceeded
from harness.runtime.state import State


@contextmanager
def worker_lock(path):
    """为任务库取得跨进程独占锁，锁随文件句柄关闭或进程退出释放。"""
    with open(str(path) + ".worker.lock", "a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("该任务库已有 Worker。") from None
        yield


def execute(store, run_id, model: Model, registry):
    """执行已领取的任务。每推进一步就保存状态，并检查是否应交回控制权。"""
    while True:
        # 每步重新读取状态，以响应 App Server 提交的取消或中断。
        row = store.snapshot(run_id)
        if row["status"] != "running":
            return
        state = State.load(row["checkpoint"])
        error = ""
        if row["cancel_requested"]:
            status = event = "cancelled"
        elif row["interrupt_requested_at"] is not None:
            status, event = "running", "interrupt_acknowledged"
        else:
            try:
                event = advance(state, model, registry)
                status = state.phase if state.phase in {"approval", "completed"} else "running"
            except (BudgetExceeded, StepLimitExceeded) as exc:
                status, event, error = "expired", "budget_exhausted", str(exc)
            except Exception as exc:
                status, event, error = "failed", "failed", "执行失败（" + type(exc).__name__ + "）。"
                # 工具抛出异常前可能已产生副作用，需要人工核对执行情况。
                if state.phase == "invoking" and state.invocation_replay_safe is not True:
                    status = state.phase = event = "uncertain"
        try:
            store.save(row, state, status, event, error)
        except Conflict:
            return  # 旧检查点不能覆盖中断或已提交的任务切换。
        if status != "running":
            return


def run_queue(store, model_for, registry, stop, *, once=False, prepare_tools=None):
    """领取任务并执行，停止信号在两次任务之间检查。"""
    while not stop.is_set():
        run_id = store.claim()
        if run_id is not None:
            row = store.snapshot(run_id)
            tools = registry if prepare_tools is None else prepare_tools(row, registry)
            execute(store, run_id, model_for(row["model"]), tools)
        if once:
            return
        if run_id is None:
            stop.wait(0.1)
