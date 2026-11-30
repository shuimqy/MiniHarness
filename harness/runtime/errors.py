"""运行时与调用方共享的执行异常。"""


class StepLimitExceeded(RuntimeError):
    """模型请求次数已达到本轮上限。"""


class BudgetExceeded(ValueError):
    """任务时间或 Token 预算已耗尽。"""
