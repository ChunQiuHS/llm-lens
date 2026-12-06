"""假上游：模拟 OpenAI 与 Anthropic 协议，支持普通与 SSE 流式响应。

用法：
    python scripts/fake_upstream.py --port 8899 --delay-ms 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse


def _sse(payload: dict[str, Any]) -> bytes:
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")


def _sse_event(event: str, payload: dict[str, Any]) -> bytes:
    return (
        f"event: {event}\ndata: "
        + json.dumps(payload, ensure_ascii=False)
        + "\n\n"
    ).encode("utf-8")


def _prompt_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            )
    return " ".join(parts)


def _split(text: str, size: int = 4) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)] or [""]


def create_app(delay: float) -> FastAPI:
    app = FastAPI(title="llm-lens fake upstream")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "fake-upstream"}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [
                {"id": "fake-gpt", "object": "model"},
                {"id": "fake-claude", "object": "model"},
            ],
        }

    @app.post("/v1/chat/completions", response_model=None)
    async def chat_completions(request: Request):
        payload = await request.json()
        text = _prompt_text(payload)
        prompt_tokens = max(1, len(text) // 4)
        completion_text = (
            "这是假上游返回的流式内容，用于验证 llm-lens 的 SSE 转发与 TTFT 采集。"
            if payload.get("stream")
            else "这是假上游返回的非流式内容。"
        )
        completion_tokens = max(1, len(completion_text) // 2)
        model = payload.get("model") or "fake-gpt"
        created = int(time.time())

        if delay > 0:
            await asyncio.sleep(delay)

        if payload.get("stream"):

            async def events() -> AsyncIterator[bytes]:
                base = {
                    "id": "chatcmpl-fake-stream",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                }
                yield _sse(
                    {
                        **base,
                        "choices": [
                            {"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}
                        ],
                    }
                )
                for piece in _split(completion_text):
                    if delay > 0:
                        await asyncio.sleep(delay)
                    yield _sse(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": piece},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                yield _sse(
                    {
                        **base,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                )
                yield _sse(
                    {
                        **base,
                        "choices": [],
                        "usage": {
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "total_tokens": prompt_tokens + completion_tokens,
                        },
                    }
                )
                yield b"data: [DONE]\n\n"

            return StreamingResponse(events(), media_type="text/event-stream")

        return JSONResponse(
            {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": completion_text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            }
        )

    @app.post("/v1/messages", response_model=None)
    async def anthropic_messages(request: Request):
        payload = await request.json()
        text = _prompt_text(payload)
        prompt_tokens = max(1, len(text) // 4)
        completion_text = (
            "这是假 Anthropic 上游返回的流式内容，用于验证 /v1/messages 的 SSE 转发。"
            if payload.get("stream")
            else "这是假 Anthropic 上游返回的非流式内容。"
        )
        completion_tokens = max(1, len(completion_text) // 2)
        model = payload.get("model") or "fake-claude"

        if delay > 0:
            await asyncio.sleep(delay)

        if payload.get("stream"):

            async def events() -> AsyncIterator[bytes]:
                yield _sse_event(
                    "message_start",
                    {
                        "type": "message_start",
                        "message": {
                            "id": "msg_fake",
                            "type": "message",
                            "role": "assistant",
                            "model": model,
                            "content": [],
                            "stop_reason": None,
                            "usage": {
                                "input_tokens": prompt_tokens,
                                "output_tokens": 1,
                            },
                        },
                    },
                )
                yield _sse_event(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
                for piece in _split(completion_text):
                    if delay > 0:
                        await asyncio.sleep(delay)
                    yield _sse_event(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": piece},
                        },
                    )
                yield _sse_event(
                    "content_block_stop",
                    {"type": "content_block_stop", "index": 0},
                )
                yield _sse_event(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                        "usage": {"output_tokens": completion_tokens},
                    },
                )
                yield _sse_event("message_stop", {"type": "message_stop"})

            return StreamingResponse(events(), media_type="text/event-stream")

        return JSONResponse(
            {
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [{"type": "text", "text": completion_text}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {
                    "input_tokens": prompt_tokens,
                    "output_tokens": completion_tokens,
                },
            }
        )

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="llm-lens 假上游")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument(
        "--delay-ms",
        type=float,
        default=float(os.getenv("FAKE_UPSTREAM_DELAY_MS", "20")),
        help="首字节延迟；流式模式下也作为每个 chunk 的间隔",
    )
    args = parser.parse_args()
    uvicorn.run(
        create_app(args.delay_ms / 1000),
        host=args.host,
        port=args.port,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
