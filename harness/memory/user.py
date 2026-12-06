"""用户目录中的 MEMORY.md 是跨工作区共享的长期记忆。"""

import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from harness.memory.markdown import render, sections, topic_key


@contextmanager
def _write_lock(path: Path):
    """多个工作区的服务共用用户目录，用独立锁文件串行化读改写和迁移。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield  # 关闭句柄时由系统释放锁。


class UserMemory:
    def __init__(self, home: Path, *, read_only: bool = False):
        root = home.resolve()
        self._root = root
        self.path = root / "MEMORY.md"
        self._read_only = read_only

    def _local(self, path: Path) -> Path:
        current = self._root
        for part in path.relative_to(self._root).parts:
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"用户记忆路径不能经过符号链接或目录联接：{current.name}")
        return path

    def _read(self) -> str:
        try:
            return self._local(self.path).read_bytes().decode("utf-8-sig")
        except FileNotFoundError:
            return ""

    def _replace(self, previous: str, updated: str):
        """先写同目录临时文件，再检查外部编辑并原子替换。"""
        stream = NamedTemporaryFile(dir=self.path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(updated.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            if self._read() != previous:
                raise ValueError("MEMORY.md 已被修改，请重新读取后再操作。")
            if self.path.exists():
                temporary.chmod(stat.S_IMODE(self.path.stat().st_mode))
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def document(self) -> str:
        """读取该用户所有工作区共享的长期记忆。"""
        return self._read()

    def search(self, query: str, limit: int) -> list[dict[str, str]]:
        words = query.casefold().split()
        result = []
        for item in sections(self.document()):
            text = (item.topic + " " + item.content).casefold()
            if all(word in text for word in words):
                result.append({"topic": item.topic, "content": item.content})
                if len(result) == limit:
                    break
        return result

    def save(self, topic: str, content: str) -> None:
        self._change(topic, content, remove=False)

    def forget(self, topic: str, content: str) -> bool:
        return self._change(topic, content, remove=True)

    def import_document(self, source: str, document: str) -> bool:
        """显式合并旧记忆，已有主题优先，保留用户手写的前言。"""
        if self._read_only:
            raise ValueError("只读模式禁止导入长期记忆。")
        if not document.strip():
            return False
        with _write_lock(self._local(self._root / "memory.lock")):
            previous = self._read()
            if not previous.strip():
                self._replace(previous, document)
                return True
            current = sections(previous)
            known = {topic_key(item.topic) for item in current}
            incoming = sections(document)
            preface = document[:incoming[0].start] if incoming else document
            additions = [(item.topic, item.content) for item in incoming]
            if preface.strip() not in {"", "# 项目记忆", "# 用户记忆"} and preface.strip() not in previous:
                additions.insert(0, (f"{source} 的导入说明", preface.strip()))
            added = ""
            for topic, content in additions:
                if topic_key(topic) not in known:
                    added += render(topic, content)
                    known.add(topic_key(topic))
            if not added:
                return False
            pos = current[0].start if current else len(previous)
            updated = previous[:pos] + "\n\n" + added + previous[pos:]
            if not known.issubset({topic_key(item.topic) for item in sections(updated)}):
                raise ValueError("请检查 MEMORY.md 中的代码围栏后重试导入。")
            self._replace(previous, updated)
            return True

    def _change(self, topic: str, content: str, *, remove: bool) -> bool:
        if self._read_only:
            raise ValueError("只读模式禁止修改用户记忆。")
        with _write_lock(self._local(self._root / "memory.lock")):
            document = self._read()
            items = sections(document)
            matches = [item for item in items if topic_key(item.topic) == topic_key(topic)]
            if len(matches) > 1:
                raise ValueError("MEMORY.md 中有重复主题，请先合并同名二级标题。")
            item = matches[0] if matches else None
            if remove:
                if item is None or item.content != content:
                    return False
                self._replace(document, document[:item.start] + document[item.end:])
            elif item is None or item.content != content:
                # 保留前言，新增或更新的主题放在第一条，便于检索最近约定。
                pos = items[0].start if items else len(document)
                prefix = document[:pos] or ("# 用户记忆\n\n" if not document else "")
                if prefix and not items and not prefix.replace("\r\n", "\n").endswith("\n\n"):
                    prefix += "\n\n"
                remaining = document[pos:item.start] + document[item.end:] if item else document[pos:]
                updated = prefix + render(item.topic if item else topic, content) + remaining
                if not any(topic_key(entry.topic) == topic_key(topic) for entry in sections(updated)):
                    raise ValueError("无法加入记忆主题，请检查 MEMORY.md 中是否有未闭合的代码围栏。")
                self._replace(document, updated)
        return True
