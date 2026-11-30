"""只查询工作区目录的直接子项，返回名称和类型。"""

import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ListFilesArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", title="目录查询参数")
    path: str = Field(default=".", min_length=1, description="工作区内的相对目录，默认为根目录。")


class ListFiles:
    """从指定工作区出发列出目录，识别符号链接和目录联接。"""

    replay_safe = True
    name = "list_files"
    description = "列出工作区指定目录的直接子项，返回名称和类型，包括隐藏项。"
    parameters = ListFilesArguments

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def execute(self, arguments: ListFilesArguments) -> str:
        """检查路径边界，列出最多 2000 项，按名称排序后返回 JSON。"""
        relative = Path(arguments.path)
        if relative.anchor or (os.name == "nt" and ":" in arguments.path):
            raise ValueError("请使用工作区内的相对路径。")
        try:
            # 解析链接后再判断实际目录是否仍在工作区。
            directory = (self.root / relative).resolve()
            if not directory.is_relative_to(self.root):
                raise ValueError("该路径超出工作区范围。")
            entries = []
            with os.scandir(directory) as children:
                for child in children:
                    if len(entries) >= 2000:
                        raise ValueError("目录超过 2000 项，请选择更具体的子目录。")
                    if child.is_symlink() or getattr(child, "is_junction", lambda: False)():
                        kind = "链接"
                    elif child.is_dir(follow_symlinks=False):
                        kind = "目录"
                    else:
                        kind = "文件"
                    entries.append({"名称": child.name, "类型": kind})
        except FileNotFoundError:
            raise ValueError("指定的目录不存在。") from None
        except NotADirectoryError:
            raise ValueError("指定路径不是目录。") from None
        except (OSError, RuntimeError):
            raise ValueError("无法访问指定目录。") from None
        entries.sort(key=lambda entry: entry["名称"].casefold())
        return json.dumps(entries, ensure_ascii=False)
