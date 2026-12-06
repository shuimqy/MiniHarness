"""读取工作区内的 UTF-8 文本，为模型提供带行号、可续读的片段。"""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from harness.security.workspace import check_file_content, readable_file


class ReadArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(min_length=1, description="工作区内的文本文件")
    start: int = Field(default=1, ge=1, description="起始行号，从 1 开始")
    count: int = Field(default=40, ge=1, le=200, description="最多读取的行数")


class ReadFile:
    """逐段读取文本，限制文件大小及每次返回的内容量。"""

    name = "read_file"
    description = "读取 UTF-8 文本，返回带行号的内容和下一段起始行号。"
    parameters = ReadArguments
    replay_safe = True
    operation = "read"

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def execute(self, args: ReadArguments) -> str:
        """从指定行开始读取，返回文本行和续读位置，读取受限时抛出错误。"""
        try:
            path = readable_file(self.root, args.path)
            if not path.is_file():
                raise ValueError("请选择普通文本文件。")
            with path.open("rb") as stream:
                # 多读一个字节即可判断文件是否超限。
                raw = stream.read(1024 * 1024 + 1)
        except (OSError, RuntimeError):
            raise ValueError("文件不存在或无法读取。") from None
        if len(raw) > 1024 * 1024:
            raise ValueError("文件超过 1 MiB 读取上限。")
        check_file_content(raw)
        try:
            lines = raw.decode("utf-8-sig").splitlines()
        except UnicodeDecodeError:
            raise ValueError("文件不是 UTF-8 文本。") from None
        result = []
        size = 0
        # 外部行号从 1 开始，超出字符限额时停在完整行的边界。
        for number in range(args.start, min(len(lines) + 1, args.start + args.count)):
            line = lines[number - 1]
            if size + len(line) > 12000:
                if not result:
                    raise ValueError("单行超过 12000 字符读取上限。")
                break
            result.append(f"{number}  {line}")
            size += len(line)
        end = args.start + len(result)
        return json.dumps({"行": result, "下一行": end if end <= len(lines) else None}, ensure_ascii=False)
