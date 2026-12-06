"""FastAPI 入口：生命周期管理数据库、后台写入器与上游 HTTP 客户端。"""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from .api import router as api_router
from .config import Settings, get_settings
from .dashboard import router as dashboard_router
from .db import db_alive, init_db, purge_old
from .proxy import router as proxy_router
from .writer import RecordWriter

log = logging.getLogger("llm_lens")


def _ssl_verify() -> bool | ssl.SSLContext:
    """优先使用系统证书库，兼容企业代理/杀毒软件注入的根证书。"""
    try:
        import truststore
    except ImportError:
        return True
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """构建应用；transport 仅用于测试注入 httpx.MockTransport。"""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(settings.db_path)
        removed = purge_old(settings.db_path, settings.retention_days)
        if removed:
            log.info("已按保留策略清理 %s 条过期记录", removed)

        writer = RecordWriter(
            settings.db_path,
            batch_size=settings.batch_size,
            flush_interval=settings.flush_interval_ms / 1000,
            max_queue=settings.queue_size,
        )
        writer.start()
        client = httpx.AsyncClient(
            transport=transport,
            verify=_ssl_verify(),
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
            follow_redirects=False,
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=50,
                keepalive_expiry=30.0,
            ),
        )
        app.state.writer = writer
        app.state.client = client
        try:
            yield
        finally:
            await writer.stop()
            await client.aclose()

    app = FastAPI(
        title="llm-lens",
        description="本地 LLM 调用观测代理",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.include_router(proxy_router)
    app.include_router(api_router)
    app.include_router(dashboard_router)

    @app.get("/healthz", tags=["health"])
    async def healthz(request: Request) -> JSONResponse:
        ok = db_alive(request.app.state.settings.db_path)
        if not ok:
            return JSONResponse(
                {"status": "error", "db": "unavailable"}, status_code=503
            )
        return JSONResponse({"status": "ok", "db": "ok", "version": __version__})

    return app


app = create_app()


def run() -> None:
    """控制台脚本入口：llm-lens。"""
    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":
    run()
