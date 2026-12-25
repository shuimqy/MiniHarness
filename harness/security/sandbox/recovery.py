"""只回收本机沙箱资源，不重新执行命令。调用方必须持有账本锁。"""

import ctypes as c
import shutil
import stat
import time
from contextlib import ExitStack

from . import _win32 as api
from ._access import revoke
from .session import Phase, SandboxSession


def wait_empty(job):
    """主进程退出不代表后代已退出。等待 Job 中活动进程数降至零。"""
    deadline = time.monotonic() + 5
    info = api.JobAccounting()
    while True:
        api.check(api.query_job(job, 1, c.byref(info), c.sizeof(info), None))
        if info.active == 0:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("沙箱仍有活动进程。")
        time.sleep(0.01)


def _check_job(session):
    job = api.open_job(4, False, session.profile)  # JOB_OBJECT_QUERY
    if job:
        try:
            wait_empty(job)
        finally:
            api.close(job)
    elif c.get_last_error() != 2:
        raise c.WinError(c.get_last_error())


def directory_id(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError("沙箱目录不是普通目录。")
    return f"{info.st_dev}:{info.st_ino}"


def _revoke_all(session, recorded_sid):
    ledger = session.ledger
    entries = ledger.pending(session.id)
    if not entries:
        return
    errors = []
    with ExitStack() as stack:
        sid = api.P()
        if api.derive_sid(session.profile, c.byref(sid)):
            raise OSError("无法核对容器身份。")
        stack.callback(api.free_sid, sid)
        name = c.c_wchar_p()
        api.check(api.sid_string(sid, c.byref(name)))
        stack.callback(api.local_free, name)
        if name.value != recorded_sid:
            raise PermissionError("容器身份不匹配。")
        for entry in entries:
            try:
                ledger.mark(session.id, entry["path"], "REVOKING")
                revoke(entry, sid)
                ledger.mark(session.id, entry["path"], "REVOKED")
            except (OSError, ValueError) as exc:
                errors.append(exc)
    if errors:
        raise errors[0]


def cleanup(session):
    """清理可以重复调用。任何未能核实的资源留待下次重试。"""
    if session.phase == Phase.CLOSED:
        return
    if session.phase != Phase.CLEANING:
        session.move(Phase.CLEANING)
    try:
        row = session.ledger.db.execute("SELECT * FROM sessions WHERE id=?", (session.id,)).fetchone()
        _check_job(session)
        try:
            _revoke_all(session, row["sid"])
        finally:
            # 即使某个文件已移动，也应尽量回收运行时身份和临时数据。
            hr = api.delete_profile(session.profile) & 0xFFFFFFFF
            if hr not in (0, 0x80070002, 0x80070490):
                raise OSError(f"删除 AppContainer 失败，HRESULT={hr:#x}")
            try:
                current = directory_id(session.scratch)
            except FileNotFoundError:
                pass
            else:
                if row["scratch_id"] is None:
                    # mkdir 与记录目录 ID 之间崩溃时还没有启动命令，只允许删除空目录。
                    session.scratch.rmdir()
                elif current != row["scratch_id"]:
                    raise PermissionError("临时目录身份不匹配。")
                else:
                    shutil.rmtree(session.scratch)
        session.move(Phase.CLOSED)
    except Exception as exc:
        session.move(Phase.RECOVERY_REQUIRED, f"{type(exc).__name__}: {exc}"[:512])
        raise


def recover(ledger):
    failed = []
    for row in ledger.unfinished():
        try:
            cleanup(SandboxSession(ledger, row["id"], Phase(row["phase"])))
        except (OSError, ValueError, RuntimeError):
            failed.append(row["id"])
    return failed
