"""工作区工具的访问边界与敏感文件读取规则。"""

import os
from pathlib import Path


def workspace_path(root: Path, requested: str, *, strict: bool = False) -> Path:
    """解析工作区相对路径，检查符号链接或目录联接的最终目标。"""
    relative = Path(requested)
    if relative.anchor or (os.name == "nt" and ":" in requested):
        raise ValueError("请使用工作区内的相对路径。")
    path = (root / relative).resolve(strict=strict)
    if not path.is_relative_to(root):
        raise ValueError("该路径超出工作区范围。")
    return path


def readable_file(root: Path, requested: str) -> Path:
    """检查输入路径与实际目标，拒绝读取凭据和内部状态。"""
    path = workspace_path(root, requested, strict=True)
    relative = Path(requested)
    # 同时检查用户输入与解析后的路径，覆盖用链接访问受限目录的情况。
    parts = {part.lower() for part in (*relative.parts, *path.relative_to(root).parts)}
    if any(part.startswith(".env") for part in parts) or parts & {".git", ".ssh", ".aws", ".miniharness"}:
        raise ValueError("禁止读取凭据或内部状态文件。")
    if path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"} or path.name.lower().startswith("id_"):
        raise ValueError("禁止读取密钥文件。")
    return path


def check_file_content(raw: bytes) -> None:
    """拒绝二进制或包含私钥标记的内容。"""
    if b"\x00" in raw or b"PRIVATE KEY-----" in raw:
        raise ValueError("无法读取二进制文件或私钥。")
