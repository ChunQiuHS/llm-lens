"""透明转发 /v1/chat/completions，并异步记录 token、成本、延迟与 TTFT。"""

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


@router.post("/chat/completions")
async def chat_completions(request: Request) -> Response:
    settings = request.app.state.settings
    writer = request.app.state.writer
    client: httpx.AsyncClient = request.app.state.client

    body = await request.body()
    trace_id = uuid.uuid4().hex
    endpoint = request.url.path

    payload: dict[str, Any] | None = None
    try:
        loaded = json.loads(body) if body else None
        if isinstance(loaded, dict):
            payload = loaded
    except (ValueError, UnicodeDecodeError):
        payload = None

    stream = bool(payload.get("stream")) if payload else False
    model = payload.get("model") if payload else None
    if not isinstance(model, str):
        model = None
    project = (request.headers.get("x-llm-project") or "default").strip() or "default"
    preview = extract_preview(payload, settings.preview_chars)
    request_hash = hashlib.sha256(body).hexdigest()

    url = settings.upstream.rstrip("/") + endpoint
    if request.url.query:
        url += "?" + request.url.query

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

        parsed: dict[str, Any] | None = None
        try:
            loaded = json.loads(content)
            if isinstance(loaded, dict):
                parsed = loaded
        except (ValueError, UnicodeDecodeError):
            parsed = None

        observed_model = parsed.get("model") if parsed else None
        prompt_tokens, completion_tokens, total_tokens = _parse_usage(
            parsed.get("usage") if parsed else None
        )
        error = None
        if upstream.status_code >= 400:
            error = f"upstream_status_{upstream.status_code}: {_error_summary(content)}"

        writer.submit(
            _build_record(
                trace_id=trace_id,
                project=project,
                model=model or (observed_model if isinstance(observed_model, str) else None),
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
        ttft_ms: float | None = None
        usage: dict[str, Any] | None = None
        stream_error: str | None = None
        disconnected = False
        seen_model = model
        buffer = ""
        # 增量解码，避免多字节 UTF-8 字符被 chunk 边界截断
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")

        try:
            async for chunk in upstream.aiter_bytes():
                if not chunk:
                    continue
                # 先转发，再解析，保证客户端尽快收到字节
                yield chunk
                buffer += decoder.decode(chunk)
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.rstrip("\r")
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if isinstance(event.get("model"), str):
                        seen_model = event["model"]
                    if event.get("usage"):
                        usage = event["usage"]
                    choices = event.get("choices") or []
                    if ttft_ms is None and choices:
                        delta = choices[0].get("delta") or {}
                        if (
                            delta.get("content") is not None
                            or delta.get("reasoning_content")
                            or delta.get("tool_calls")
                        ):
                            ttft_ms = (time.perf_counter() - started) * 1000
        except (asyncio.CancelledError, GeneratorExit):
            # 客户端主动断开：Starlette 会取消生成器
            disconnected = True
            raise
        except Exception as exc:  # noqa: BLE001 - 流已开始，无法再改状态码
            stream_error = f"stream_error: {type(exc).__name__}: {exc}"
            log.warning("流式转发异常 trace_id=%s: %s", trace_id, exc)
        finally:
            latency_ms = (time.perf_counter() - started) * 1000
            prompt_tokens, completion_tokens, total_tokens = _parse_usage(usage)
            error = "client_disconnect" if disconnected else stream_error
            writer.submit(
                _build_record(
                    trace_id=trace_id,
                    project=project,
                    model=seen_model,
                    endpoint=endpoint,
                    status=upstream.status_code,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    latency_ms=latency_ms,
                    ttft_ms=ttft_ms,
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

    return StreamingResponse(relay(), status_code=upstream.status_code, headers=response_headers)
