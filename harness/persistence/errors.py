"""任务存储向调用方报告的异常。"""


class Conflict(ValueError):
    """任务版本已变化，或请求与当前状态不符。"""


class QuotaExceeded(ValueError):
    """活跃任务数量已达到提交上限。"""
