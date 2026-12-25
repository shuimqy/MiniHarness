"""Windows 10+ 原生 AppContainer 和 Job Object 所需的 Win32 绑定。"""

import ctypes as c
from ctypes import wintypes as w


class SecurityCapabilities(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("capabilities", c.c_void_p),
                ("count", w.DWORD), ("reserved", w.DWORD)]


class StartupInfoEx(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                ("title", w.LPWSTR), ("position_size_and_flags", w.DWORD * 8),
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", c.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
                ("attributes", c.c_void_p)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE),
                ("pid", w.DWORD), ("tid", w.DWORD)]


class BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64),
                ("flags", w.DWORD), ("min_working_set", c.c_size_t),
                ("max_working_set", c.c_size_t), ("active_processes", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_uint64 * 6),
                ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
                ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


def _bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())
    return ok


kernel = c.WinDLL("kernel32", use_last_error=True)
windows_dir = _bind(kernel, "GetWindowsDirectoryW", w.UINT, w.LPWSTR, w.UINT)
security = c.WinDLL("advapi32", use_last_error=True)
userenv = c.WinDLL("userenv", use_last_error=True)
P, S, D, B, H, N = c.c_void_p, w.LPCWSTR, w.DWORD, w.BOOL, w.HANDLE, c.c_size_t
create_profile = _bind(userenv, "CreateAppContainerProfile", c.c_long, S, S, S, P, D, P)
delete_profile = _bind(userenv, "DeleteAppContainerProfile", c.c_long, S)
sid_string = _bind(security, "ConvertSidToStringSidW", B, P, P)
free_sid = _bind(security, "FreeSid", P, P)
local_free = _bind(kernel, "LocalFree", P, P)
create_job = _bind(kernel, "CreateJobObjectW", H, P, S)
set_job = _bind(kernel, "SetInformationJobObject", B, H, D, P, D)
terminate_job = _bind(kernel, "TerminateJobObject", B, H, D)
init_attrs = _bind(kernel, "InitializeProcThreadAttributeList", B, P, D, D, P)
update_attr = _bind(kernel, "UpdateProcThreadAttribute", B, P, D, N, P, N, P, P)
delete_attrs = _bind(kernel, "DeleteProcThreadAttributeList", None, P)
create_process = _bind(kernel, "CreateProcessW", B, S, w.LPWSTR, P, P, B, D, P, S, P, P)
open_token = _bind(security, "OpenProcessToken", B, H, D, P)
token_info = _bind(security, "GetTokenInformation", B, H, D, P, D, P)
resume = _bind(kernel, "ResumeThread", D, H)
close = _bind(kernel, "CloseHandle", B, H)
wait = _bind(kernel, "WaitForSingleObject", D, H, D)
exit_code = _bind(kernel, "GetExitCodeProcess", B, H, P)
open_file = _bind(kernel, "CreateFileW", H, S, D, D, P, D, D, H)
final_path = _bind(kernel, "GetFinalPathNameByHandleW", D, H, w.LPWSTR, D, D)
get_security = _bind(security, "GetSecurityInfo", D, H, D, D, P, P, P, P, P)
set_security = _bind(security, "SetSecurityInfo", D, H, D, D, P, P, P, P)
set_entries = _bind(security, "SetEntriesInAclW", D, D, P, P, P)


class Trustee(c.Structure):
    _fields_ = [("multiple", P), ("operation", D), ("form", D), ("kind", D), ("sid", P)]


class ExplicitAccess(c.Structure):
    _fields_ = [("mask", D), ("mode", D), ("inheritance", D), ("trustee", Trustee)]

derive_sid = _bind(userenv, "DeriveAppContainerSidFromAppContainerName", c.c_long, S, P)
query_job = _bind(kernel, "QueryInformationJobObject", B, H, D, P, D, P)
open_job = _bind(kernel, "OpenJobObjectW", H, D, B, S)
file_info = _bind(kernel, "GetFileInformationByHandleEx", B, H, D, P, D)
get_ace = _bind(security, "GetAce", B, P, D, P)
equal_sid = _bind(security, "EqualSid", B, P, P)
delete_ace = _bind(security, "DeleteAce", B, P, D)


class JobAccounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("faults", D), ("total", D), ("active", D), ("terminated", D)]
parse_sid = _bind(security, "ConvertStringSidToSidW", B, S, P)
