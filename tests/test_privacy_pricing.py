"""脱敏、预览与计费单元测试。"""

from __future__ import annotations

import pytest

from app.pricing import compute_cost, match_model
from app.privacy import extract_preview, mask_secrets


def test_mask_secrets() -> None:
    raw = (
        "key sk-abcdefghijklmnopqrstuvwx email a.b+c@example.com "
        "phone 13800138000 another sk-short "
        "anthropic sk-ant-api03-abcdefghijklmn "
        "github ghp_abcdefghijklmnopqrstuvwxyz0123456789 "
        "aws AKIAABCDEFGHIJKLMNOP "
        "google AIzaSyA1234567890abcdefghijklmnopqrstuv "
        "slack xoxb-1234567890-abcdefghij "
        "Authorization: Bearer abcdefghijklmnop"
    )
    masked = mask_secrets(raw)
    assert "sk-***" in masked
    assert "sk-abcdefghijklmnopqrstuvwx" not in masked
    assert "sk-ant-api03" not in masked
    assert "a.b+c@example.com" not in masked
    assert "***@***" in masked
    assert "13800138000" not in masked
    assert "1**********" in masked
    assert "ghp_" not in masked
    assert "AKIAABCDEFGHIJKLMNOP" not in masked
    assert "AIzaSy" not in masked
    assert "xoxb-" not in masked
    assert "abcdefghijklmnop" not in masked
    # 幂等
    assert mask_secrets(masked) == masked


def test_extract_preview_masks_and_truncates() -> None:
    payload = {
        "messages": [
            {"role": "system", "content": "you are helpful"},
            {"role": "user", "content": "sk-abcdefghijklmnop " + "y" * 200},
        ]
    }
    preview = extract_preview(payload, limit=80)
    assert preview.startswith("sk-*** ")
    assert len(preview) == 80

    multimodal = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe this"},
                    {"type": "image_url", "image_url": {"url": "http://x"}},
                ],
            }
        ]
    }
    assert extract_preview(multimodal) == "describe this"

    # 没有 messages 时回退到 prompt
    assert extract_preview({"prompt": "  hello   world  "}) == "hello world"
    assert extract_preview(None) == ""


def test_pricing_known_models() -> None:
    assert match_model("gpt-4o") == "gpt-4o"
    assert match_model("gpt-4o-mini-2024-07-18") == "gpt-4o-mini"
    assert match_model("openai/gpt-4o") == "gpt-4o"
    assert match_model("claude-3-5-sonnet-20241022") == "claude-3-5-sonnet"
    assert match_model("claude-sonnet-4-5-20250929") == "claude-sonnet-4-5"
    assert match_model("claude-sonnet-4-20250514") == "claude-sonnet-4"
    assert match_model("deepseek-reasoner") == "deepseek-reasoner"
    assert match_model("deepseek-chat") == "deepseek-chat"
    assert match_model("deepseek-flash") == "deepseek-flash"
    assert match_model("deepseek-v4-pro") == "deepseek-v4-pro"
    assert match_model("gpt-6.2-astra-2026-01-01") == "gpt-6.2-astra"
    assert match_model("claude-opus-5-5-20260101") == "claude-opus-5-5"
    assert match_model("qwen3.7-plus-2026-05-26") == "qwen3.7-plus"
    assert match_model("qwen-plus-2025-01-01") == "qwen-plus"
    assert match_model("gemini-2.5-flash") == "gemini-2.5-flash"
    assert match_model("unknown-model") is None
    assert match_model(None) is None

    cost, known = compute_cost("gpt-4o", 100, 50)
    assert known is True
    assert cost == pytest.approx(0.00075)

    cost, known = compute_cost("gpt-4o-mini-2024-07-18", 1_000_000, 0)
    assert known is True
    assert cost == pytest.approx(0.15)

    cost, known = compute_cost("deepseek-flash", 1_000_000, 1_000_000)
    assert known is True
    assert cost == pytest.approx(1.50)


def test_pricing_unknown_or_missing_usage() -> None:
    assert compute_cost("unknown-model", 1000, 1000) == (0.0, False)
    assert compute_cost("gpt-4o", None, None) == (0.0, False)
    assert compute_cost(None, 10, 10) == (0.0, False)
