"""使用回环 TCP 上的 JSON Lines 接入 App Server。"""

from __future__ import annotations

import hmac
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from secrets import token_hex
from socketserver import StreamRequestHandler, ThreadingTCPServer
from typing import TYPE_CHECKING

from service.protocol import RequestError

if TYPE_CHECKING:
    from service.app_server import AppServer


MAX_REQUEST = 128 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
TOKEN_ENV = "HARNESS_LOCAL_TOKEN"


def _encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n"


class LocalClient:
    """连接本机 App Server，每次请求独立，便于中断后重新查询。"""

    def __init__(self, port: int, token: str):
        self.port = port
        self._token = token

    def request(self, method: str, params: dict) -> dict:
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=15) as connection:
                connection.sendall(_encode({"token": self._token, "method": method, "params": params}))
                with connection.makefile("rb") as reader:
                    line = reader.readline(MAX_RESPONSE + 1)
            if len(line) > MAX_RESPONSE or not line.endswith(b"\n"):
                raise ValueError("响应长度无效")
            response = json.loads(line)
        except (OSError, ValueError) as exc:
            raise RequestError("unavailable", "无法与本地 App Server 通信。") from exc
        if "error" in response:
            raise RequestError(**response["error"])
        return response["result"]


class _RequestHandler(StreamRequestHandler):
    timeout = 15

    def handle(self):
        try:
            line = self.rfile.readline(MAX_REQUEST + 1)
            if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                return
            data = json.loads(line)
            if not isinstance(data, dict):
                raise RequestError("invalid_params", "请求必须是 JSON 对象。")
            token = data.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(token.encode(), self.server.token):
                raise RequestError("unauthorized", "本地接口认证失败。")
            method, params = data.get("method"), data.get("params")
            if not isinstance(method, str) or not isinstance(params, dict):
                raise RequestError("invalid_params", "请求缺少操作名或参数。")
            response = {"result": self.server.app.request(method, params)}
        except RequestError as exc:
            response = {"error": exc.payload()}
        except ValueError:
            response = {"error": {"code": "invalid_params", "message": "请求格式无效。"}}
        except Exception:
            response = {"error": {"code": "internal", "message": "本地 App Server 执行失败。"}}
        try:
            self.wfile.write(_encode(response))
        except OSError:
            pass  # 客户端可能已经关闭连接，任务状态仍保存在 App Server。


class LocalServer(ThreadingTCPServer):
    """由本地传输层转发请求，所有任务规则交给 App Server。"""

    daemon_threads = True

    def __init__(self, app: AppServer, token: str, port: int = 0):
        if not token:
            raise ValueError("本地接口令牌不能为空。")
        self.app = app
        self.token = token.encode()
        super().__init__(("127.0.0.1", port), _RequestHandler)


@contextmanager
def launch_local_server():
    """启动专属的本地 App Server，通过启动消息获取它的回环端口。"""
    token = token_hex(32)
    options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    with subprocess.Popen(
        [sys.executable, "-m", "interfaces.server", "--port", "0", "--child"],
        env={**os.environ, TOKEN_ENV: token},
        stdout=subprocess.PIPE,
        stdin=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        **options,
    ) as process:
        try:
            line = process.stdout.readline()
            if not line:
                raise RequestError("unavailable", "本地 App Server 启动失败。")
            try:
                port = int(line)
            except ValueError as exc:
                raise RequestError("unavailable", "本地 App Server 返回了无效的启动信息。") from exc
            yield LocalClient(port, token)
        finally:
            # 主动关闭管道也能让服务器在客户端意外退出后清理子进程。
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait()
