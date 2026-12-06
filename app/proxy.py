"""透明转发 OpenAI / Anthropic 协议，并异步记录 token、成本、延迟与 TTFT。

支持：
- POST /v1/chat/completions（OpenAI 协议，记录）
- POST /v1/messages（Anthropic 协议，记录）
- 其余 /v1/*（models、count_tokens、embeddings、responses 等）原样透传
"""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .config import Settings
from .db import iso_now
from .pricing import compute_cost
from .privacy import extract_preview, mask_secrets

router = APIRouter(prefix="/v1", tags=["proxy"])
log = logging.getLogger("llm_lens.proxy")

TRACE_HEADER = "X-LLM-Lens-Trace-Id"

# 逐跳头不应转发
REQUEST_DROP_HEADERS = {
    "host",
    "content-length",
    "connection",
    "keep-alive",
    "accept-encoding",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
RESPONSE_DROP_HEADERS = {
    "content-length",
    "content-encoding",
    "transfer-encoding",
    "connection",
    "keep-alive",
}

# Anthropic Messages 及其子路径（如 count_tokens）走 Anthropic 上游
ANTHROPIC_PREFIX = "/v1/messages"


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_usage(usage: Any) -> tuple[int | None, int | None, int | None]:
    """兼容 OpenAI（prompt/completion）与部分网关（input/output）字段。"""
    if not isinstance(usage, dict):
        return None, None, None
    prompt = _to_int(usage.get("prompt_tokens", usage.get("input_tokens")))
    completion = _to_int(usage.get("completion_tokens", usage.get("output_tokens")))
    total = _to_int(usage.get("total_tokens"))
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    return prompt, completion, total


def _parse_anthropic_usage(usage: Any) -> tuple[int | None, int | None, int | None]:
    """Anthropic usage：input/output，缓存 token 计入输入侧。"""
    if not isinstance(usage, dict):
        return None, None, None
    prompt = _to_int(usage.get("input_tokens"))
    cache_creation = _to_int(usage.get("cache_creation_input_tokens")) or 0
    cache_read = _to_int(usage.get("cache_read_input_tokens")) or 0
    if prompt is not None:
        prompt += cache_creation + cache_read
    completion = _to_int(usage.get("output_tokens"))
    total = None
    if prompt is not None or completion is not None:
        total = (prompt or 0) + (completion or 0)
    return prompt, completion, total


def _load_json_object(body: bytes) -> dict[str, Any] | None:
    try:
        loaded = json.loads(body) if body else None
    except (ValueError, UnicodeDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _forward_request_headers(request: Request) -> dict[str, str]:
    return {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in REQUEST_DROP_HEADERS
    }


def _forward_response_headers(headers: httpx.Headers) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.multi_items()
        if key.lower() not in RESPONSE_DROP_HEADERS
    }


def _upstream_base(request: Request, settings: Settings, endpoint: str) -> str:
    """按路径与鉴权头选择上游：Anthropic 路径或只有 x-api-key 时走 Anthropic。"""
    if endpoint == ANTHROPIC_PREFIX or endpoint.startswith(ANTHROPIC_PREFIX + "/"):
        return settings.anthropic_upstream
    if request.headers.get("x-api-key") and not request.headers.get("authorization"):
        return settings.anthropic_upstream
    return settings.upstream


def _build_url(base: str, endpoint: str, query: str) -> str:
    url = base.rstrip("/") + endpoint
    if query:
        url += "?" + query
    return url


def _build_record(
    *,
    trace_id: str,
    project: str,
    model: str | None,
    endpoint: str,
    status: int | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    latency_ms: float,
    ttft_ms: float | None,
    stream: bool,
    error: str | None,
    request_hash: str,
    preview: str,
) -> dict[str, Any]:
    cost, cost_known = compute_cost(model, prompt_tokens, completion_tokens)
    return {
        "trace_id": trace_id,
        "project": project,
        "model": model,
        "endpoint": endpoint,
        "status": status,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cost": cost,
        "cost_known": 1 if cost_known else 0,
        "latency_ms": round(latency_ms, 2),
        "ttft_ms": round(ttft_ms, 2) if ttft_ms is not None else None,
        "stream": 1 if stream else 0,
        "error": error,
        "request_hash": request_hash,
        "preview": preview,
        "created_at": iso_now(),
    }


def _error_summary(raw: bytes, limit: int = 300) -> str:
    text = raw.decode("utf-8", "ignore")
    text = mask_secrets(" ".join(text.split()))
    return text[:limit]


def _new_stream_state(model: str | None) -> dict[str, Any]:
    return {
        "model": model,
        "usage": None,
        "prompt": None,
        "completion": None,
        "ttft": None,
    }


def _mark_ttft(state: dict[str, Any], started: float) -> None:
    if state["ttft"] is None:
        state["ttft"] = (time.perf_counter() - started) * 1000


def _consume_openai_event(
    event: dict[str, Any], state: dict[str, Any], started: float
) -> None:
    if isinstance(event.get("model"), str):
        state["model"] = event["model"]
    if event.get("usage"):
        state["usage"] = event["usage"]
    choices = event.get("choices") or []
    if not choices:
        return
    delta = choices[0].get("delta") or {}
    if (
        delta.get("content") is not None
        or delta.get("reasoning_content")
        or delta.get("tool_calls")
    ):
        _mark_ttft(state, started)


def _consume_anthropic_event(
    event: dict[str, Any], state: dict[str, Any], started: float
) -> None:
    kind = event.get("type")
    if kind == "message_start":
        message = event.get("message") or {}
        if isinstance(message.get("model"), str):
            state["model"] = message["model"]
        usage = message.get("usage")
        if isinstance(usage, dict):
            state["prompt"], _, _ = _parse_anthropic_usage(usage)
    elif kind == "content_block_delta":
        delta = event.get("delta") or {}
        if delta.get("type") in {"text_delta", "thinking_delta", "input_json_delta"}:
            _mark_ttft(state, started)
    elif kind == "message_delta":
        usage = event.get("usage")
        if isinstance(usage, dict) and usage.get("output_tokens") is not None:
            state["completion"] = _to_int(usage.get("output_tokens"))


def _usage_from_state(
    protocol: str, state: dict[str, Any]
) -> tuple[int | None, int | None, int | None]:
    if protocol == "anthropic":
        prompt = state["prompt"]
        completion = state["completion"]
        if prompt is None and completion is None:
            return None, None, None
        return prompt, completion, (prompt or 0) + (completion or 0)
    return _parse_usage(state["usage"])


def _usage_from_body(
    payload: dict[str, Any] | None, protocol: str
) -> tuple[int | None, int | None, int | None]:
    usage = payload.get("usage") if payload else None
    if protocol == "anthropic":
        return _parse_anthropic_usage(usage)
    return _parse_usage(usage)


async def _proxy(request: Request, *, protocol: str) -> Response:
    """转发并记录一次 chat/messages 调用。protocol 决定 usage 与 SSE 解析方式。"""
    settings: Settings = request.app.state.settings
    writer = request.app.state.writer
    client: httpx.AsyncClient = request.app.state.client

    body = await request.body()
    trace_id = uuid.uuid4().hex
    endpoint = request.url.path

    payload = _load_json_object(body)
    stream = bool(payload.get("stream")) if payload else False
    model = payload.get("model") if payload else None
    if not isinstance(model, str):
        model = None
    project = (request.headers.get("x-llm-project") or "default").strip() or "default"
    preview = extract_preview(payload, settings.preview_chars)
    request_hash = hashlib.sha256(body).hexdigest()

    url = _build_url(
        _upstream_base(request, settings, endpoint), endpoint, request.url.query
    )
    headers = _forward_request_headers(request)
    started = time.perf_counter()

    try:
        if stream:
            upstream = await client.send(
                client.build_request("POST", url, content=body, headers=headers),
                stream=True,
            )
        else:
            # 非流式直接读完整响应，少一层流式包装
            upstream = await client.request(
                "POST", url, content=body, headers=headers
            )
    except httpx.HTTPError as exc:
        latency_ms = (time.perf_counter() - started) * 1000
        error = f"upstream_unreachable: {type(exc).__name__}: {exc}"
        writer.submit(
            _build_record(
                trace_id=trace_id,
                project=project,
                model=model,
                endpoint=endpoint,
                status=502,
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                latency_ms=latency_ms,
                ttft_ms=None,
                stream=stream,
                error=error,
                request_hash=request_hash,
                preview=preview,
            )
        )
        return JSONResponse(
            {"error": {"message": error, "type": "upstream_unreachable"}},
            status_code=502,
            headers={TRACE_HEADER: trace_id},
        )

    response_headers = _forward_response_headers(upstream.headers)
    response_headers[TRACE_HEADER] = trace_id

    # 上游报错或客户端没有要求流式：读完整个响应，透传状态码与 body
    if not stream or upstream.status_code >= 400:
        try:
            content = await upstream.aread()
        finally:
            await upstream.aclose()
        latency_ms = (time.perf_counter() - started) * 1000

        parsed = _load_json_object(content)
        observed_model = parsed.get("model") if parsed else None
        prompt_tokens, completion_tokens, total_tokens = _usage_from_body(
            parsed, protocol
        )
        error = None
        if upstream.status_code >= 400:
            error = f"upstream_status_{upstream.status_code}: {_error_summary(content)}"

        writer.submit(
            _build_record(
                trace_id=trace_id,
                project=project,
                model=model
                or (observed_model if isinstance(observed_model, str) else None),
                endpoint=endpoint,
                status=upstream.status_code,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                latency_ms=latency_ms,
                ttft_ms=None,
                stream=stream,
                error=error,
                request_hash=request_hash,
                preview=preview,
            )
        )
        return Response(
            content=content,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    async def relay() -> AsyncIterator[bytes]:
        state = _new_stream_state(model)
        stream_error: str | None = None
        disconnected = False
        buffer = ""
        # 增量解码，避免多字节 UTF-8 字符被 chunk 边界截断
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")

        def consume(line: str) -> None:
            line = line.rstrip("\r")
            if not line.startswith("data:"):
                return
            data = line[5:].strip()
            if not data or data == "[DONE]":
                return
            try:
                event = json.loads(data)
            except ValueError:
                return
            if not isinstance(event, dict):
                return
            if protocol == "anthropic":
                _consume_anthropic_event(event, state, started)
            else:
                _consume_openai_event(event, state, started)

        try:
            async for chunk in upstream.aiter_bytes():
                if not chunk:
                    continue
                # 先转发，再解析，保证客户端尽快收到字节
                yield chunk
                buffer += decoder.decode(chunk)
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    consume(line)
            if buffer:
                consume(buffer)
        except (asyncio.CancelledError, GeneratorExit):
            # 客户端主动断开：Starlette 会取消生成器
            disconnected = True
            raise
        except Exception as exc:  # noqa: BLE001 - 流已开始，无法再改状态码
            stream_error = f"stream_error: {type(exc).__name__}: {exc}"
            log.warning("流式转发异常 trace_id=%s: %s", trace_id, exc)
        finally:
            latency_ms = (time.perf_counter() - started) * 1000
            prompt_tokens, completion_tokens, total_tokens = _usage_from_state(
                protocol, state
            )
            error = "client_disconnect" if disconnected else stream_error
            writer.submit(
                _build_record(
                    trace_id=trace_id,
                    project=project,
                    model=state["model"],
                    endpoint=endpoint,
                    status=upstream.status_code,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    latency_ms=latency_ms,
                    ttft_ms=state["ttft"],
                    stream=True,
                    error=error,
                    request_hash=request_hash,
                    preview=preview,
                )
            )
            try:
                await upstream.aclose()
            except BaseException:  # noqa: BLE001 - 断开场景下清理失败可忽略
                pass

    return StreamingResponse(
        relay(), status_code=upstream.status_code, headers=response_headers
    )


@router.post("/chat/completions")
async def chat_completions(request: Request) -> Response:
    """OpenAI 兼容端点：TRAE、DeepSeek harness、OpenAI SDK 等。"""
    return await _proxy(request, protocol="openai")


@router.post("/messages")
async def anthropic_messages(request: Request) -> Response:
    """Anthropic Messages 端点：Claude Code 等。"""
    return await _proxy(request, protocol="anthropic")


@router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    include_in_schema=False,
)
async def passthrough(request: Request, path: str) -> Response:
    """其余 /v1/* 请求原样透传，保证 /v1/models、count_tokens 等可用。"""
    settings: Settings = request.app.state.settings
    client: httpx.AsyncClient = request.app.state.client

    endpoint = request.url.path
    body = await request.body()
    trace_id = uuid.uuid4().hex
    url = _build_url(
        _upstream_base(request, settings, endpoint), endpoint, request.url.query
    )
    headers = _forward_request_headers(request)

    try:
        upstream = await client.send(
            client.build_request(
                request.method, url, content=body if body else None, headers=headers
            ),
            stream=True,
        )
    except httpx.HTTPError as exc:
        error = f"upstream_unreachable: {type(exc).__name__}: {exc}"
        return JSONResponse(
            {"error": {"message": error, "type": "upstream_unreachable"}},
            status_code=502,
            headers={TRACE_HEADER: trace_id},
        )

    response_headers = _forward_response_headers(upstream.headers)
    response_headers[TRACE_HEADER] = trace_id

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes():
                if chunk:
                    yield chunk
        finally:
            try:
                await upstream.aclose()
            except BaseException:  # noqa: BLE001 - 断开场景下清理失败可忽略
                pass

    return StreamingResponse(
        relay(), status_code=upstream.status_code, headers=response_headers
    )
