"""提供任务提交、查询、审批、恢复、取消和 SSE 订阅的 HTTP 接口。"""

import asyncio
import hmac
import json
import os
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from harness.context.config import DEFAULT_TASK_TOKENS
from harness.persistence.errors import Conflict, QuotaExceeded
from harness.persistence.store import TERMINAL
from service.config import store_from_env, user_memory
from service.app_server import AppServer
from service.protocol import StartTurn


class Submit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=12000)
    max_steps: int = Field(8, ge=1, le=32)
    max_tokens: int = Field(DEFAULT_TASK_TOKENS, ge=256, le=DEFAULT_TASK_TOKENS)
    timeout: int = Field(120, ge=1, le=1800)


class Decision(BaseModel):
    binding: str = Field(min_length=64, max_length=64)
    allow: bool


class Resolution(BaseModel):
    binding: str = Field(min_length=64, max_length=64)
    result: str = Field(max_length=12000)
    success: bool


def create_app(store=None, token=None):
    """创建带认证的 API，使用传入的任务存储或环境配置。"""
    secret = token or os.getenv("HARNESS_API_TOKEN")
    if not secret:
        raise RuntimeError("请设置 HARNESS_API_TOKEN。")
    store = store or store_from_env()
    memory = user_memory(read_only=True)
    server = AppServer(store, read_memory=memory.document)

    def authenticate(authorization: Annotated[str | None, Header()] = None):
        """核对 Bearer 令牌。此依赖应用到所有任务路由。"""
        expected = ("Bearer " + secret).encode()
        if not hmac.compare_digest((authorization or "").encode(), expected):
            raise HTTPException(401, "身份验证失败。", headers={"WWW-Authenticate": "Bearer"})

    app = FastAPI(dependencies=[Depends(authenticate)], docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "任务不存在。"}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(QuotaExceeded)
    async def quota(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=429)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # 向客户端指出错误字段和原因类型，避免回显请求内容。
        fields = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse({"detail": "请求参数无效。", "fields": fields}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        return JSONResponse({"detail": "任务服务异常。"}, status_code=500)

    @app.post("/runs", status_code=202)
    def submit(body: Submit):
        return server.start_turn(StartTurn(**body.model_dump()))

    @app.get("/runs/{run_id}")
    def status(run_id: str):
        return store.public(run_id)

    @app.post("/runs/{run_id}/cancel")
    def cancel(run_id: str):
        store.cancel(run_id)
        return store.public(run_id)

    @app.post("/runs/{run_id}/approve")
    def approve(run_id: str, body: Decision):
        store.decision(run_id, body.binding, body.allow)
        return store.public(run_id)

    @app.post("/runs/{run_id}/resume")
    def resume(run_id: str, body: Resolution):
        store.resume(run_id, body.binding, body.result, body.success)
        return store.public(run_id)

    @app.get("/runs/{run_id}/events")
    def events(run_id: str, request: Request, after: int = 0,
               last_event_id: Annotated[int | None, Header(alias="Last-Event-ID")] = None):
        """按事件 ID 持续发送新事件，可在重连后从上次收到的位置继续。"""
        store.status(run_id)
        cursor = after if last_event_id is None else last_event_id
        if not 0 <= cursor <= (1 << 63) - 1:
            raise HTTPException(422, "事件 ID 超出可用范围。")

        async def stream():
            """从游标逐批取事件。发完终态任务的积压事件后关闭流。"""
            position = cursor
            while not await request.is_disconnected():
                # 先读状态再查事件，确保读到终态时能查到同一事务提交的终态事件。
                status = await asyncio.to_thread(store.status, run_id)
                batch = await asyncio.to_thread(store.events, run_id, position)
                for item in batch:
                    position = item["id"]
                    yield f"id: {position}\nevent: {item['kind']}\ndata: {json.dumps(item)}\n\n"
                if len(batch) < 100 and status in TERMINAL:
                    break
                if not batch:
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(1)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def main():
    """读取端口配置并启动只监听本机的 Uvicorn 服务。"""
    uvicorn.run("interfaces.api.app:create_app", factory=True, host="127.0.0.1",
                port=int(os.getenv("HARNESS_PORT", "8000")), access_log=False)
