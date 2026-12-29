"""会话级权限及客户端共用的选项说明。"""

from enum import StrEnum


class PermissionMode(StrEnum):
    READ_ONLY = "read-only"
    ASK = "ask"
    DEFAULT = ASK  # 保留原有 Python 接口，客户端只展示 ask。
    AUTO = "auto"

    @classmethod
    def _missing_(cls, value):
        # 旧版启动参数 default 等价于询问审批。
        return cls.ASK if value == "default" else None


PROFILES = {
    PermissionMode.READ_ONLY: ("只读", "允许读取，禁止修改和 Shell"),
    PermissionMode.ASK: ("询问审批", "修改文件、记忆和执行命令前询问"),
    PermissionMode.AUTO: ("自动审批", "自动编辑普通文件并执行简单查询，其他操作仍需确认"),
}


def profiles(locked=False):
    return [{"mode": mode.value, "label": label, "description": description}
            for mode, (label, description) in PROFILES.items()
            if not locked or mode == PermissionMode.READ_ONLY]
