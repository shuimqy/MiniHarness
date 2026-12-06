"""解析 MEMORY.md 的二级标题。编辑单个主题时保留其他段落的原文。"""

import json
import re
from dataclasses import dataclass

_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")


@dataclass(frozen=True)
class Section:
    topic: str
    content: str
    start: int
    end: int


def topic_key(topic: str) -> str:
    """沿用旧 SQLite NOCASE 对 ASCII 主题名的比较规则。"""
    return topic.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


def sections(document: str) -> list[Section]:
    headings = []
    offset = 0
    fence = ""
    for line in document.splitlines(keepends=True):
        end = offset + len(line)
        match = _FENCE.match(line.rstrip("\r\n"))
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
        elif match:
            fence = match[1]
        elif line.startswith("## ") and (topic := line[3:].strip()):
            # 多行主题按 JSON 字符串写在一行，兼容旧库中的主题。
            if topic.startswith('"'):
                try:
                    decoded = json.loads(topic)
                    if isinstance(decoded, str):
                        topic = decoded
                except ValueError:
                    pass
            headings.append((topic, offset, end))
        offset = end

    result = []
    for index, (topic, start, body) in enumerate(headings):
        end = headings[index + 1][1] if index + 1 < len(headings) else len(document)
        content = document[body:end].strip()
        lines = content.split("\n")
        if all(line == ">" or line.startswith("> ") for line in lines):
            content = "\n".join(line[2:] for line in lines)
        result.append(Section(topic, content, start, end))
    return result


def render(topic: str, content: str) -> str:
    """引用正文，让多行内容中的标题和代码围栏保持在同一条记忆内。"""
    heading = json.dumps(topic, ensure_ascii=False) if len(topic.splitlines()) != 1 or topic.startswith('"') else topic
    quoted = "\n".join("> " + line for line in content.split("\n"))
    return f"## {heading}\n\n{quoted}\n\n"
