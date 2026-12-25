"""用 Windows AppContainer 执行本机程序，工作目录和身份仅供一次调用。"""

import _winapi
import ctypes as c
import msvcrt
import time
import os
import subprocess
import sqlite3
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

from . import CommandResult, SandboxUnavailable
from . import _win32 as api
from ._access import check_ambient, grant_inputs
from .ledger import PermissionLedger
from .policy import DEFAULT_POLICY
from .recovery import cleanup, directory_id, recover, wait_empty
from .session import Phase, SandboxSession


SECURITY_CAPABILITIES = 0x00020009
HANDLE_LIST = 0x00020002
JOB_LIST = 0x0002000D
KILL_ON_JOB_CLOSE = 0x2000
ACTIVE_PROCESS_LIMIT = 0x8
JOB_MEMORY_LIMIT = 0x200
CREATE_SUSPENDED = 0x4
EXTENDED_STARTUPINFO_PRESENT = 0x80000
CREATE_UNICODE_ENVIRONMENT = 0x400
WAIT_TIMEOUT = 258


def _identity(stack, session, system):
    """只授权本次创建的容器和目录。退出时删除配置。"""
    sid = api.P()
    profile = session.profile
    scratch = session.scratch
    hr = api.create_profile(profile, profile, profile, None, 0, c.byref(sid))
    if hr != 0:
        raise OSError(f"无法创建 AppContainer，HRESULT={hr:#x}")
    stack.callback(api.free_sid, sid)
    name = c.c_wchar_p()
    api.check(api.sid_string(sid, c.byref(name)))
    stack.callback(api.local_free, name)
    session.ledger.db.execute("UPDATE sessions SET sid=? WHERE id=?", (name.value, session.id))
    result = subprocess.run(
        [system / "icacls.exe", scratch, "/grant", f"*{name.value}:(OI)(CI)M"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
    )
    if result.returncode:
        raise OSError("无法向 AppContainer 授予临时目录权限。")
    return api.SecurityCapabilities(sid)


def _job(stack, session, policy):
    """在创建进程时就加入作业，避免子进程在绑定前启动。"""
    c.set_last_error(0)
    job = api.H(api.check(api.create_job(None, session.profile)))
    if c.get_last_error() == 183:
        api.close(job)
        raise PermissionError("作业名称冲突。")
    stack.callback(api.close, job)
    limits = api.ExtendedLimits()
    limits.basic.flags = KILL_ON_JOB_CLOSE | ACTIVE_PROCESS_LIMIT | JOB_MEMORY_LIMIT
    limits.basic.active_processes = policy.max_processes
    limits.job_memory = policy.memory_bytes
    api.check(api.set_job(job, 9, c.byref(limits), c.sizeof(limits)))
    return job


def _verify_container(process, expected_sid):
    """在第一条用户指令执行前核对 TokenIsAppContainer。"""
    token = api.H()
    api.check(api.open_token(process, 0x8, c.byref(token)))
    try:
        value, size = api.D(), api.D()
        api.check(api.token_info(token, 29, c.byref(value), c.sizeof(value), c.byref(size)))
        if not value.value:
            raise PermissionError("进程没有 AppContainer 令牌。")
        # TokenAppContainerSid / TokenCapabilities，拒绝身份错配或意外获得的能力。
        for field in (31, 30):
            api.token_info(token, field, None, 0, c.byref(size))
            if not size.value:
                raise c.WinError(c.get_last_error())
            buffer = c.create_string_buffer(size.value)
            api.check(api.token_info(token, field, buffer, len(buffer), c.byref(size)))
            if field == 31:
                actual = api.P.from_buffer(buffer).value
                if not actual or not api.equal_sid(actual, expected_sid):
                    raise PermissionError("容器令牌与授权身份不匹配。")
            elif api.D.from_buffer(buffer).value:
                raise PermissionError("沙箱令牌包含未申请的能力。")
    finally:
        api.close(token)


def _launch(stack, scratch, executable, command, env, caps, job, handles, session):
    """设置空能力列表和作业约束，仅传递指定的标准流句柄。"""
    size = api.N()
    attributes = ((SECURITY_CAPABILITIES, caps), (JOB_LIST, job), (HANDLE_LIST, handles))
    api.init_attrs(None, len(attributes), 0, c.byref(size))
    if not size.value:
        raise c.WinError(c.get_last_error())
    attrs = c.create_string_buffer(size.value)
    api.check(api.init_attrs(attrs, len(attributes), 0, c.byref(size)))
    stack.callback(api.delete_attrs, attrs)
    for key, value in attributes:
        api.check(api.update_attr(attrs, 0, key, c.byref(value), c.sizeof(value), None, None))

    startup = api.StartupInfoEx()
    startup.position_size_and_flags[7] = 0x100  # STARTF_USESTDHANDLES
    startup.stdin, startup.stdout = handles
    startup.stderr = startup.stdout
    startup.cb = c.sizeof(startup)
    startup.attributes = c.addressof(attrs)
    info = api.ProcessInfo()
    flags = CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | subprocess.CREATE_NO_WINDOW
    command = c.create_unicode_buffer(command)
    api.check(api.create_process(str(executable), command, None, None, True, flags, env,
                                 str(scratch), c.byref(startup), c.byref(info)))
    stack.callback(api.close, info.process)
    stack.callback(api.close, info.thread)
    _verify_container(info.process, caps.sid)
    session.move(Phase.RUNNING)
    api.check(api.resume(info.thread) != 0xFFFFFFFF)
    return info.process


def _capture(process, reader, timeout_ms, limit):
    """持续排空管道，限制返回字节数。子进程持有写端时也不等待 EOF。"""
    deadline = time.monotonic() + timeout_ms / 1000
    output = bytearray()
    done = False
    while True:
        available, _ = _winapi.PeekNamedPipe(msvcrt.get_osfhandle(reader), 0)
        if available:
            data = os.read(reader, min(available, 65536))
            output.extend(data[:limit + 1 - len(output)])
        if done:
            return bytes(output[:limit]), len(output) > limit
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("沙箱执行超时。")
        status = api.wait(process, 0 if available else min(10, int(remaining * 1000)))
        api.check(status in (0, WAIT_TIMEOUT))
        done = status == 0


class WindowsSandbox:
    """每次调用使用独立身份，无网络能力，仅向明确申请的文件授予读权限。"""

    def __init__(self, home=None, policy=DEFAULT_POLICY):
        self.home = (home or Path.home() / ".miniharness" / "sandbox").resolve()
        self.policy = policy

    def recover(self):
        """服务启动时即使未启用 Shell，也回收上次运行的残留。"""
        if not (self.home / "ledger.sqlite3").exists():
            return []
        with PermissionLedger.locked(self.home) as ledger:
            return recover(ledger)

    def run(self, executable: Path, args: Sequence[str], *, timeout_ms: int = 5000) -> int:
        command = subprocess.list2cmdline([executable, *args])
        return self._run(executable, command, timeout_ms)[0]

    def shell(self, root, command, files, *, timeout_ms):
        # cmd /s /c 的最外层引号由 cmd 移除，内部命令保持用户审批时的原文。
        line = f'cmd.exe /d /s /c "{command}"'
        code, data, truncated = self._run(None, line, timeout_ms, root, files)
        try:
            output = data.decode("utf-8")
        except UnicodeDecodeError:
            output = data.decode("oem", errors="replace")
        return CommandResult(code, output, truncated)

    def _run(self, executable, command, timeout_ms, workspace=None, files=None):
        if (executable is not None and not executable.is_absolute()) or "\0" in command:
            raise ValueError("需要绝对程序路径和不含空字符的参数。")
        if not 1 <= timeout_ms <= 60000:
            raise ValueError("执行时限应为 1 至 60000 毫秒。")
        timeout_ms = min(timeout_ms, self.policy.timeout_ms)
        try:
            with PermissionLedger.locked(self.home) as ledger:
                if recover(ledger):
                    raise SandboxUnavailable("存在未清理的沙箱资源，请检查沙箱账本。")
                session = SandboxSession.create(ledger)
                try:
                    return self._execute(session, executable, command, timeout_ms, workspace, files)
                finally:
                    cleanup(session)
        except sqlite3.Error as exc:
            # 命令可能已经启动，不得将账本异常当成明确未执行。
            raise RuntimeError("沙箱账本不可用。") from exc

    def _execute(self, session, executable, command, timeout_ms, workspace, files):
        root = c.create_unicode_buffer(32768)
        api.check(api.windows_dir(root, len(root)))
        system = Path(root.value) / "System32"
        executable = executable or system / "cmd.exe"
        with ExitStack() as stack:
            scratch = session.scratch
            scratch.mkdir()
            session.ledger.db.execute("UPDATE sessions SET scratch_id=? WHERE id=?",
                                      (directory_id(scratch), session.id))
            try:
                paths = self.policy.inputs(workspace, files, self.home) if files else []
                check_ambient(self.policy.critical_paths(workspace, paths, self.home))
                caps = _identity(stack, session, system)
                job = _job(stack, session, self.policy)
                grant_inputs(stack, session, paths, caps.sid, self.policy)
                session.move(Phase.READY)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                if workspace is None:
                    raise
                raise SandboxUnavailable("沙箱或只读授权不可用，请检查文件及系统权限。") from exc
            variables = self.policy.environment(system, scratch, workspace)
            env = c.create_unicode_buffer("".join(
                f"{k}={variables[k]}\0" for k in sorted(variables, key=str.casefold)
            ))
            reader, writer = os.pipe()
            stack.callback(os.close, reader)
            stack.callback(os.close, writer)
            null = stack.enter_context(open(os.devnull, "rb"))
            handles = (api.H * 2)(msvcrt.get_osfhandle(null.fileno()), msvcrt.get_osfhandle(writer))
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            try:
                process = _launch(stack, scratch, executable, command, env, caps, job, handles, session)
            except OSError as exc:
                if workspace is None:
                    raise
                raise SandboxUnavailable("Windows 无法启动隔离进程。") from exc
            finally:
                for handle in handles:
                    os.set_handle_inheritable(handle, False)
            try:
                output, truncated = _capture(process, reader, timeout_ms, self.policy.output_bytes)
                code = api.D()
                api.check(api.exit_code(process, c.byref(code)))
                return code.value, output, truncated
            finally:
                api.check(api.terminate_job(job, 1))
                wait_empty(job)
