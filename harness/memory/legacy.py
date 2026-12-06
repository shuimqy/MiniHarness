"""仅在用户显式导入时读取旧工作区的 Markdown 和 SQLite 记忆。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from harness.memory.markdown import render, sections, topic_key


def workspace_document(workspace: Path) -> str:
    root = workspace.resolve(strict=True)
    path = root / "MEMORY.md"
    database = root / ".miniharness" / "memory.sqlite3"
    for source in (path, database):
        if source.resolve() != source:
            raise ValueError("旧记忆路径不能经过符号链接或目录联接。")
    document = path.read_bytes().decode("utf-8-sig") if path.is_file() else ""
    if database.is_file() and not (database.parent / "memory-md-migrated").exists():
        known = {topic_key(item.topic) for item in sections(document)}
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT topic, content FROM memories ORDER BY updated_ns DESC, topic")
            extra = "".join(render(topic, content) for topic, content in rows if topic_key(topic) not in known)
        if extra:
            document = document.rstrip() + "\n\n" + extra
    return document
