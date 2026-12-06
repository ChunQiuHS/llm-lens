"""脱敏、预览与计费单元测试。"""

from __future__ import annotations

import pytest

from app.pricing import compute_cost, match_model
from app.privacy import extract_preview, mask_secrets


def test_mask_secrets() -> None:
    raw = (
        "key sk-abcdefghijklmnopqrstuvwx email a.b+c@example.com "
        "phone 13800138000 another sk-short"
    )
    masked = mask_secrets(raw)
    assert "sk-***" in masked
    assert "sk-abcdefghijklmnopqrstuvwx" not in masked
    assert "a.b+c@example.com" not in masked
    assert "***@***" in masked
    assert "13800138000" not in masked
    assert "1**********" in masked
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
    assert match_model("deepseek-chat") == "deepseek-chat"
    assert match_model("qwen-plus-2025-01-01") == "qwen-plus"
    assert match_model("unknown-model") is None
    assert match_model(None) is None

    cost, known = compute_cost("gpt-4o", 100, 50)
    assert known is True
    assert cost == pytest.approx(0.00075)

    cost, known = compute_cost("gpt-4o-mini-2024-07-18", 1_000_000, 0)
    assert known is True
    assert cost == pytest.approx(0.15)


def test_pricing_unknown_or_missing_usage() -> None:
    assert compute_cost("unknown-model", 1000, 1000) == (0.0, False)
    assert compute_cost("gpt-4o", None, None) == (0.0, False)
    assert compute_cost(None, 10, 10) == (0.0, False)
