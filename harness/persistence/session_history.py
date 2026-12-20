"""会话历史按完成顺序写入 JSONL。调用方持有 SQLite 写锁并提交文件游标。"""

import hashlib
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from harness.context.messages import system_prefix
from harness.core.protocols import decode_message


class SessionHistory:
    """同一数据库的每个会话使用独立文件，文件名不直接使用客户端输入。"""

    def __init__(self, database: Path):
        self.directory = database.parent / (database.name + ".sessions")

    def _path(self, session_id):
        name = hashlib.sha256(session_id.encode()).hexdigest()
        return self.directory / (name + ".jsonl")

    def records(self, session_id, end, start=0):
        """逐行返回已提交区间内的起止位置与记录，支持直接定位单个轮次。"""
        if start < 0 or start > end:
            raise ValueError("无效的会话历史位置。")
        if start == end:
            return
        with self._path(session_id).open("rb") as stream:
            stream.seek(start)
            while start < end:
                line = stream.readline(end - start)
                if not line.endswith(b"\n"):
                    raise ValueError("已提交的会话历史不完整。")
                record = json.loads(line)
                if record["session_id"] != session_id:
                    raise ValueError("会话历史与当前会话不匹配。")
                yield start, stream.tell(), record
                start = stream.tell()

    def turn_record(self, session_id, row):
        """用字节范围定位并校验单轮归档。"""
        records = self.records(session_id, row["completed_end"], row["completed_start"])
        try:
            entry = next(records, None)
            if entry is None or entry[1] != row["completed_end"] or entry[2]["run_id"] != row["id"]:
                raise ValueError("任务与归档位置不匹配。")
            return entry[2]
        finally:
            records.close()

    def read_turn(self, session_id, row):
        return [decode_message(item) for item in self.turn_record(session_id, row)["messages"]]

    def answer(self, row):
        """只读指定任务的一行 JSONL，防止取到同一会话后续轮次的答案。"""
        last = self.turn_record(row["session_id"], row)["messages"][-1]
        if last.get("role") != "assistant":
            raise ValueError("已归档任务缺少最终答复。")
        return last["text"]

    def read(self, session_id, end):
        """只读取 SQLite 已提交的字节范围，忽略进程退出时遗留的文件尾部。"""
        messages = []
        for _, _, record in self.records(session_id, end):
            messages[:system_prefix(messages)] = [decode_message(item) for item in record["system"]]
            messages.extend(decode_message(item) for item in record["messages"])
        return messages

    def append(self, session_id, run_id, state, end):
        """首条记录包含既有历史，此后每行只追加本轮消息并更新系统前缀。"""
        prefix = system_prefix(state.messages)
        start = state.history_size if end else prefix
        record = {"session_id": session_id, "run_id": run_id, "recorded_at": time.time(),
                  "system": [asdict(item) for item in state.messages[:prefix]],
                  "messages": [asdict(item) for item in state.messages[start:]]}
        encoded = (json.dumps(record, ensure_ascii=False) + "\n").encode()
        self.directory.mkdir(exist_ok=True)
        path = self._path(session_id)
        with path.open("r+b" if path.exists() else "w+b") as stream:
            if stream.seek(0, os.SEEK_END) < end:
                raise ValueError("已提交的会话历史不完整。")
            stream.truncate(end)
            stream.seek(end)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
            return stream.tell()
