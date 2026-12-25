"""上下文窗口与整项任务的累计调用预算分别配置。"""

import os
from dataclasses import dataclass, fields


DEFAULT_TASK_TOKENS = 256 * 1024


@dataclass(frozen=True)
class ContextConfig:
    context_window: int = 128 * 1024
    reserve_tokens: int = 16 * 1024
    keep_recent_tokens: int = 16 * 1024
    max_summary_tokens: int = 4 * 1024

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in vars(self).values()):
            raise ValueError("上下文参数必须为正数。")
        if self.keep_recent_tokens + self.max_summary_tokens >= self.threshold:
            raise ValueError("近期消息与摘要上限之和必须小于压缩阈值。")

    @property
    def threshold(self):
        return self.context_window - self.reserve_tokens

    @classmethod
    def from_env(cls):
        """每个新任务读取一次，恢复时沿用检查点中的配置。"""
        return cls(**{f.name: int(os.getenv("HARNESS_" + f.name.upper(), f.default)) for f in fields(cls)})
