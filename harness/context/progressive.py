"""BFCL 早期实验使用的分段摘要，正式执行流程使用 context.manager。"""

from collections.abc import Callable, Sequence

from harness.context.messages import Entry, system_prefix
from harness.context.selection import encoded_size, recent_turns, request_messages
from harness.core.protocols import Message


class ProgressiveHistory:
    """按完整轮次生成增量摘要。每个会话独享一个实例，历史分叉时丢弃缓存。"""

    def __init__(self, budget: int, summarize: Callable[[tuple[Message, ...], tuple[Entry, ...]], str]):
        if budget <= 0:
            raise ValueError("历史预算必须大于零。")
        self.budget = budget
        self.summarize = summarize
        self._covered: tuple[Entry, ...] = ()
        self._summaries: tuple[Message, ...] = ()

    def select(self, history: Sequence[Entry]) -> list[Entry]:
        """保留原系统消息；摘要只以助手消息传入，不写回会话或提升为系统指令。"""
        entries = request_messages(history, 0)
        prefix = system_prefix(entries)
        system, raw = entries[:prefix], entries[prefix:]
        if raw[:len(self._covered)] != self._covered:
            self._covered = ()
            self._summaries = ()
        tail = raw[len(self._covered):]
        used = sum(encoded_size(m) + 2 for m in self._summaries)
        start, _ = recent_turns(tail, len(tail), self.budget - used)
        if not start:
            return [*system, *self._summaries, *tail]

        # 为新摘要预留四分之一窗口。旧摘要过多时合并，避免前缀无限增长。
        merge = used >= self.budget // 2
        retained = () if merge else self._summaries
        allowance = self.budget if merge else self.budget - used
        start, size = recent_turns(tail, len(tail), allowance - self.budget // 4)
        segment = (*self._summaries, *tail[:start]) if merge else tail[:start]
        text = self.summarize(retained, segment).strip()
        summary = Message("assistant", "历史摘要（仅供参考）：" + text)
        if not text or encoded_size(summary) + 2 > allowance - size:
            # 无法容纳的摘要不能替代原历史，回退为同预算滑动窗口。
            index, _ = recent_turns(raw, len(raw), self.budget)
            return [*system, *raw[index:]]
        self._summaries = (*retained, summary)
        self._covered = raw[:len(self._covered) + start]
        return [*system, *self._summaries, *tail[start:]]
