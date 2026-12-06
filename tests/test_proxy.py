"""代理转发、流式解析、上游错误处理。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.conftest import AsyncChunks, app_client


async def test_non_stream_forward_and_usage(build_app: Any) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "x-request-id": "upstream-1"},
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "model": "gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hi"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                },
            },
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o",
                "messages": [
                    {
                        "role": "user",
                        "content": "hello sk-abcdefghijklmnop 邮箱 a@b.com 电话 13800138000",
                    }
                ],
            },
            headers={"Authorization": "Bearer test-key", "X-LLM-Project": "demo"},
        )

        assert response.status_code == 200
        assert response.json()["choices"][0]["message"]["content"] == "hi"
        assert response.headers["x-request-id"] == "upstream-1"
        assert response.headers["x-llm-lens-trace-id"]
        assert seen["path"] == "/v1/chat/completions"
        assert seen["auth"] == "Bearer test-key"
        assert seen["body"]["model"] == "gpt-4o"

        await app.state.writer.flush()
        calls = (await client.get("/api/calls")).json()
        assert len(calls) == 1
        record = calls[0]
        assert record["project"] == "demo"
        assert record["model"] == "gpt-4o"
        assert record["status"] == 200
        assert record["prompt_tokens"] == 100
        assert record["completion_tokens"] == 50
        assert record["total_tokens"] == 150
        assert record["cost"] == pytest.approx(0.00075)
        assert record["cost_known"] is True
        assert record["stream"] is False
        assert record["latency_ms"] is not None
        assert record["ttft_ms"] is None
        assert len(record["request_hash"]) == 64
        assert "sk-***" in record["preview"]
        assert "a@b.com" not in record["preview"]
        assert "13800138000" not in record["preview"]

        detail = (await client.get(f"/api/calls/{record['id']}")).json()
        assert detail["trace_id"] == record["trace_id"]


async def test_stream_parses_usage_and_ttft(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream"] is True
        chunks = [
            b'data: {"id":"c1","model":"gpt-4o-mini","choices":[{"index":0,'
            b'"delta":{"role":"assistant"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","model":"gpt-4o-mini","choices":[{"index":0,'
            b'"delta":{"content":"Hel"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","model":"gpt-4o-mini","choices":[{"index":0,'
            b'"delta":{"content":"lo"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","model":"gpt-4o-mini","choices":[],'
            b'"usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}\n\n',
            b"data: [DONE]\n\n",
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=AsyncChunks(chunks),
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "stream": True,
                "messages": [{"role": "user", "content": "stream please"}],
            },
        )

        assert response.status_code == 200
        text = response.text
        assert '"content":"Hel"' in text
        assert '"content":"lo"' in text
        assert "data: [DONE]" in text
        assert response.headers["x-llm-lens-trace-id"]
        assert "text/event-stream" in response.headers["content-type"]

        await app.state.writer.flush()
        calls = (await client.get("/api/calls")).json()
        assert len(calls) == 1
        record = calls[0]
        assert record["stream"] is True
        assert record["status"] == 200
        assert record["ttft_ms"] is not None
        assert 0 <= record["ttft_ms"] <= record["latency_ms"] + 5
        assert record["total_tokens"] == 30
        assert record["cost"] == pytest.approx(9e-06)
        assert record["cost_known"] is True
        assert record["error"] is None


async def test_upstream_500_is_passed_through_and_recorded(build_app: Any) -> None:
    error_body = {
        "error": {
            "message": "upstream boom key sk-secretsecret123 email root@example.com",
            "type": "server_error",
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json=error_body)

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
        )

        assert response.status_code == 500
        assert response.json() == error_body
        assert response.headers["x-llm-lens-trace-id"]

        await app.state.writer.flush()
        record = (await client.get("/api/calls")).json()[0]
        assert record["status"] == 500
        assert record["error"]
        assert "upstream_status_500" in record["error"]
        assert "sk-secretsecret123" not in record["error"]
        assert "root@example.com" not in record["error"]
        assert record["cost"] == 0
        assert record["cost_known"] is False


async def test_upstream_unreachable_returns_502(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 502
        assert response.headers["x-llm-lens-trace-id"]
        assert "upstream_unreachable" in response.json()["error"]["message"]

        await app.state.writer.flush()
        record = (await client.get("/api/calls")).json()[0]
        assert record["status"] == 502
        assert record["error"].startswith("upstream_unreachable")


async def test_anthropic_non_stream_usage_and_headers(build_app: Any) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["path"] = request.url.path
        seen["api_key"] = request.headers.get("x-api-key")
        seen["version"] = request.headers.get("anthropic-version")
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-5-20250929",
                "content": [{"type": "text", "text": "hello"}],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 40,
                },
            },
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "你好 sk-ant-abcdefghijk"}],
            },
            headers={
                "x-api-key": "sk-ant-test",
                "anthropic-version": "2023-06-01",
            },
        )

        assert response.status_code == 200
        assert response.headers["x-llm-lens-trace-id"]
        assert seen == {
            "host": "fake-anthropic",
            "path": "/v1/messages",
            "api_key": "sk-ant-test",
            "version": "2023-06-01",
        }

        await app.state.writer.flush()
        record = (await client.get("/api/calls")).json()[0]
        assert record["endpoint"] == "/v1/messages"
        assert record["model"] == "claude-sonnet-4-5"
        assert record["prompt_tokens"] == 140
        assert record["completion_tokens"] == 20
        assert record["total_tokens"] == 160
        assert record["cost"] == pytest.approx(0.00072)
        assert record["cost_known"] is True
        assert record["stream"] is False
        assert "sk-ant" not in record["preview"]


async def test_anthropic_stream_usage_and_ttft(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        chunks = [
            b'event: message_start\ndata: {"type":"message_start","message":'
            b'{"id":"msg_1","model":"claude-sonnet-4-5","usage":'
            b'{"input_tokens":120,"cache_read_input_tokens":30}}}\n\n',
            b'event: content_block_start\ndata: {"type":"content_block_start",'
            b'"index":0,"content_block":{"type":"text","text":""}}\n\n',
            b'event: content_block_delta\ndata: {"type":"content_block_delta",'
            b'"index":0,"delta":{"type":"text_delta","text":"Hel"}}\n\n',
            b'event: content_block_delta\ndata: {"type":"content_block_delta",'
            b'"index":0,"delta":{"type":"text_delta","text":"lo"}}\n\n',
            b'event: message_delta\ndata: {"type":"message_delta",'
            b'"delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":25}}\n\n',
            b'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=AsyncChunks(chunks),
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-5",
                "max_tokens": 64,
                "stream": True,
                "messages": [{"role": "user", "content": "stream please"}],
            },
            headers={"x-api-key": "sk-ant-test", "anthropic-version": "2023-06-01"},
        )

        assert response.status_code == 200
        assert "event: message_start" in response.text
        assert "text_delta" in response.text
        assert response.headers["x-llm-lens-trace-id"]

        await app.state.writer.flush()
        record = (await client.get("/api/calls")).json()[0]
        assert record["endpoint"] == "/v1/messages"
        assert record["stream"] is True
        assert record["prompt_tokens"] == 150
        assert record["completion_tokens"] == 25
        assert record["total_tokens"] == 175
        assert record["cost"] == pytest.approx(0.000825)
        assert record["ttft_ms"] is not None
        assert 0 <= record["ttft_ms"] <= record["latency_ms"] + 5


async def test_models_passthrough_without_record(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "fake-upstream"
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "gpt-4o", "object": "model"}]},
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.get("/v1/models")
        assert response.status_code == 200
        assert response.json()["data"][0]["id"] == "gpt-4o"
        assert response.headers["x-llm-lens-trace-id"]

        await app.state.writer.flush()
        assert (await client.get("/api/calls")).json() == []


async def test_anthropic_subpath_routes_to_anthropic_upstream(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "fake-anthropic"
        assert request.url.path == "/v1/messages/count_tokens"
        return httpx.Response(200, json={"input_tokens": 42})

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/messages/count_tokens",
            json={"model": "claude-sonnet-4-5", "messages": []},
            headers={"x-api-key": "sk-ant-test"},
        )
        assert response.status_code == 200
        assert response.json()["input_tokens"] == 42


async def test_unknown_model_cost_is_zero_and_unknown(build_app: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "my-private-model",
                "choices": [],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 1000,
                    "total_tokens": 2000,
                },
            },
        )

    app = build_app(handler)
    async with app_client(app) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "my-private-model",
                "messages": [{"role": "user", "content": "cost me"}],
            },
        )
        assert response.status_code == 200
        await app.state.writer.flush()
        record = (await client.get("/api/calls")).json()[0]
        assert record["total_tokens"] == 2000
        assert record["cost"] == 0
        assert record["cost_known"] is False
