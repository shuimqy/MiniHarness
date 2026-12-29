"""领取、运行和恢复后台任务，按步骤保存检查点。"""

import os
from contextlib import contextmanager

from harness.core.protocols import Model
from harness.persistence.errors import Conflict
from harness.recovery.checkpoint import has_unconfirmed_effect
from harness.runtime.engine import advance
from harness.runtime.errors import BudgetExceeded, StepLimitExceeded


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
    row, state = store.execution_state(run_id)
    _execute_steps(store, row, state, model, registry)


def _execute_steps(store, initial, state, model, registry, prepare_tools=None):
    """连续推进同一个内存状态，持久化检查点并在下一步开始前核验版本。"""
    tools = None
    version = initial["version"]
    while True:
        row = store.execution_control(initial["id"], version)
        if row is None:
            return
        error = ""
        if row["cancel_requested"]:
            status = event = "cancelled"
        elif row["interrupt_requested_at"] is not None:
            status, event = "running", "interrupt_acknowledged"
        else:
            try:
                # 推理等待期间用户可以切换权限。每次工具预检从原始注册表重新派生会话视图。
                if tools is None or state.phase in {"model", "tool"}:
                    tools = prepare_tools(initial, registry) if prepare_tools else registry
                event = advance(state, model, tools)
                status = state.phase if state.phase in {"approval", "completed"} else "running"
            except (BudgetExceeded, StepLimitExceeded) as exc:
                status, event, error = "expired", "budget_exhausted", str(exc)
            except Exception as exc:
                status, event, error = "failed", "failed", "执行失败（" + type(exc).__name__ + "）。"
                # 工具抛出异常前可能已产生副作用，需要人工核对执行情况。
                if has_unconfirmed_effect(state):
                    status = state.phase = event = "uncertain"
        try:
            store.save(row, state, status, event, error)
        except Conflict:
            return  # 旧检查点不能覆盖中断或已提交的任务切换。
        if status != "running":
            return
        # 每次正常提交推进一个版本。中断或任务切换会使下次核验失败。
        version += 1


def run_queue(store, model_for, registry, stop, *, once=False, prepare_tools=None):
    """领取任务并执行，停止信号在两次任务之间检查。"""
    while not stop.is_set():
        run_id = store.claim()
        if run_id is not None:
            row, state = store.execution_state(run_id)
            _execute_steps(store, row, state, model_for(row["model"]), registry, prepare_tools)
        if once:
            return
        if run_id is None:
            stop.wait(0.1)
