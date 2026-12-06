"""脱敏与预览提取：只保留少量上下文，绝不落盘完整 prompt。"""

from __future__ import annotations

import re
from typing import Any

# 常见 sk- 开头的 API key（含 Anthropic 的 sk-ant-）；保留前缀便于排查，其余替换
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
# GitHub token
_GITHUB_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")
# AWS Access Key ID
_AWS_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
# Google API key
_GOOGLE_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")
# Slack token
_SLACK_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")
# Authorization: Bearer xxx
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}")
# 邮箱
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# 中国大陆手机号
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")

_WHITESPACE_RE = re.compile(r"\s+")


def mask_secrets(text: str) -> str:
    """遮蔽常见 API key、Bearer token、邮箱、手机号。幂等，可安全重复调用。"""
    if not text:
        return ""
    text = _SK_RE.sub("sk-***", text)
    text = _GITHUB_RE.sub("gh*_***", text)
    text = _AWS_RE.sub("AKIA***", text)
    text = _GOOGLE_RE.sub("AIza***", text)
    text = _SLACK_RE.sub("xox*-***", text)
    text = _BEARER_RE.sub("Bearer ***", text)
    text = _EMAIL_RE.sub("***@***", text)
    text = _PHONE_RE.sub("1**********", text)
    return text


def _content_to_text(content: Any) -> str:
    """把 OpenAI 的 content（字符串或多模态数组）转成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return " ".join(parts)
    return str(content)


def extract_preview(payload: dict[str, Any] | None, limit: int = 80) -> str:
    """从请求体提取首条 user 消息作为预览，先脱敏再截断。"""
    raw = ""
    if isinstance(payload, dict):
        messages = payload.get("messages")
        if isinstance(messages, list):
            for message in messages:
                if isinstance(message, dict) and message.get("role") == "user":
                    raw = _content_to_text(message.get("content"))
                    break
        if not raw:
            for key in ("prompt", "input", "query"):
                if key in payload:
                    raw = _content_to_text(payload[key])
                    break
    cleaned = _WHITESPACE_RE.sub(" ", mask_secrets(raw)).strip()
    return cleaned[: max(limit, 0)]
