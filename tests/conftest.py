"""测试公共工具：注入 httpx.MockTransport，不访问外网。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.db import iso_now
from app.main import create_app


class AsyncChunks(httpx.AsyncByteStream):
    """把预置的 bytes 列表包装成异步流，用于模拟 SSE 分块到达。"""

    def __init__(self, chunks: list[bytes], delay: float = 0.005) -> None:
        self._chunks = chunks
        self._delay = delay

    async def __aiter__(self) -> AsyncIterator[bytes]:
        import asyncio

        for chunk in self._chunks:
            await asyncio.sleep(self._delay)
            yield chunk


def make_settings(tmp_path: Any, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "db_path": str(tmp_path / "lens.db"),
        "upstream": "http://fake-upstream",
        "anthropic_upstream": "http://fake-anthropic",
        "flush_interval_ms": 5,
        "batch_size": 10,
        "retention_days": 0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def build_app(tmp_path: Any) -> Callable[..., Any]:
    def factory(
        handler: Callable[[httpx.Request], httpx.Response],
        **overrides: Any,
    ) -> Any:
        settings = make_settings(tmp_path, **overrides)
        return create_app(settings=settings, transport=httpx.MockTransport(handler))

    return factory


@asynccontextmanager
async def app_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://lens.test"
        ) as client:
            yield client


def make_record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "trace_id": "trace-" + "0" * 28,
        "project": "default",
        "model": "gpt-4o",
        "endpoint": "/v1/chat/completions",
        "status": 200,
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cost": 0.0,
        "cost_known": 1,
        "latency_ms": 100.0,
        "ttft_ms": None,
        "stream": 0,
        "error": None,
        "request_hash": "a" * 64,
        "preview": "hello",
        "created_at": iso_now(),
    }
    record.update(overrides)
    return record
