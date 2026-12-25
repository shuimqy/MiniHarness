"""在同一文件句柄上核对内容、授权和撤销。禁止修改目录的继承规则。"""

import ctypes as c
import msvcrt
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path

from harness.security.workspace import check_file_content
from . import _win32 as api


SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 4
FILE_GENERIC_READ = 0x120089
WRITE_DAC = 0x40000
GRANT_ACCESS = 1
REVOKE_ACCESS = 4


def _status(code):
    if code:
        raise c.WinError(code)


@contextmanager
def _dacl(handle):
    """读取当前 DACL，安全描述符释放前保持 ACL 指针有效。"""
    acl, descriptor = api.P(), api.P()
    _status(api.get_security(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, None, None,
                             c.byref(acl), None, c.byref(descriptor)))
    try:
        if not acl:
            raise PermissionError("不支持没有访问控制列表的文件。")
        yield acl
    finally:
        api.local_free(descriptor)


def _entries(acl):
    count = c.c_ushort.from_address(acl.value + 4).value
    for index in range(count):
        ace = api.P()
        api.check(api.get_ace(acl, index, c.byref(ace)))
        kind, flags = (c.c_ubyte * 2).from_address(ace.value)
        if kind in (0, 1):
            yield index, kind, flags, api.D.from_address(ace.value + 4).value, ace.value + 8


def check_ambient(paths):
    """拒绝关键路径上已向所有应用容器开放的常规允许项，不改用户原有授权。"""
    with ExitStack() as stack:
        groups = []
        for name in ("S-1-15-2-1", "S-1-15-2-2"):
            group = api.P()
            api.check(api.parse_sid(name, c.byref(group)))
            stack.callback(api.local_free, group)
            groups.append(group)
        for path in paths:
            # READ_CONTROL | OPEN_EXISTING，打开重解析点本身而不跟随它。
            handle = api.open_file(str(path), 0x20000, 7, None, 3, 0x02200000, None)
            if handle == api.H(-1).value:
                raise c.WinError(c.get_last_error())
            try:
                with _dacl(handle) as acl:
                    for _, kind, _, mask, sid in _entries(acl):
                        if kind == 0 and mask and any(api.equal_sid(sid, group) for group in groups):
                            raise PermissionError("关键路径已向应用容器组开放。")
            finally:
                api.close(handle)


def _change(handle, sid, mode):
    """只增删本次随机 SID 的条目，撤销时重新读取当前权限。"""
    with _dacl(handle) as acl:
        # 仅删除与本次身份、标志和读权限完全一致的显式 ACE。
        matches = []
        for index, kind, flags, mask, trustee in _entries(acl):
            if api.equal_sid(trustee, sid):
                if kind or flags or mask != FILE_GENERIC_READ:
                    raise PermissionError("已有权限与本次授权不一致。")
                matches.append(index)
        if mode == REVOKE_ACCESS:
            if not matches:
                return
            if len(matches) != 1:
                raise PermissionError("无法唯一定位本次授权。")
            api.check(api.delete_ace(acl, matches[0]))
            _status(api.set_security(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                     None, None, acl, None))
            return
        if matches:
            raise PermissionError("临时身份已有权限。")
        updated = api.P()
        entry = api.ExplicitAccess(FILE_GENERIC_READ, mode, 0, api.Trustee(sid=sid))
        _status(api.set_entries(1, c.byref(entry), acl, c.byref(updated)))
        try:
            _status(api.set_security(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                     None, None, updated, None))
        finally:
            api.local_free(updated)


def _locked_file(stack: ExitStack, path: Path):
    """使用卷标识和 128 位文件 ID 核对恢复目标，避免同名文件被替换。"""
    # FILE_SHARE_READ，执行期间禁止其他进程写入、替换或删除该文件。
    handle = api.open_file(str(path), FILE_GENERIC_READ | WRITE_DAC, 1, None, 3, 0, None)
    if handle == api.H(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        api.close(handle)
        raise
    stream = stack.enter_context(os.fdopen(fd, "rb"))
    final = c.create_unicode_buffer(32768)
    size = api.check(api.final_path(handle, final, len(final), 0))
    if size >= len(final) or Path(final.value.removeprefix("\\\\?\\")) != path:
        raise ValueError("文件实际路径与申请路径不一致。")
    if os.fstat(fd).st_nlink != 1:
        raise ValueError("Shell 不接受硬链接。")
    identifier = c.create_string_buffer(24)
    api.check(api.file_info(handle, 18, identifier, len(identifier)))  # FileIdInfo
    return handle, stream, identifier.raw.hex()


def grant_inputs(stack, session, paths, sid, policy):
    for path in paths:
        handle, stream, file_id = _locked_file(stack, path)
        data = stream.read(policy.file_bytes + 1)
        if len(data) > policy.file_bytes:
            raise ValueError("Shell 输入文件超过限制。")
        check_file_content(data)
        data.decode("utf-8-sig")
        # 意图入库前排除同一身份已有的授权，避免恢复时把旧条目当成本次新增项。
        with _dacl(handle) as acl:
            if any(api.equal_sid(trustee, sid) for *_, trustee in _entries(acl)):
                raise PermissionError("文件已包含临时身份的权限。")
        session.ledger.intent(session.id, path, file_id)
        _change(handle, sid, GRANT_ACCESS)
        session.ledger.mark(session.id, path, "GRANTED")


def revoke(row, sid):
    """未写入授权、已经撤销和中途崩溃均可重复核对。"""
    with ExitStack() as stack:
        handle, _, file_id = _locked_file(stack, Path(row["path"]))
        if file_id != row["file_id"]:
            raise PermissionError("文件已被替换，保留记录等待核对。")
        _change(handle, sid, REVOKE_ACCESS)
