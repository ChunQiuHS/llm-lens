"""模型计费：单位为美元 / 每百万 token（输入, 输出）。

价格来自各厂商官方定价页（2026-12-06 抓取），仅作量级参考：
- OpenAI: https://developers.openai.com/api/docs/pricing
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing
- DeepSeek: https://api-docs.deepseek.com/quick_start/pricing/
- Qwen: https://www.alibabacloud.com/help/en/model-studio/model-pricing/
- Gemini: https://ai.google.dev/gemini-api/docs/pricing

口径说明：
- 阶梯计价模型取基础档；
- DeepSeek 取高峰时段、缓存未命中价；
- 未收录模型记 0 并标记 cost_known=0。
"""

from __future__ import annotations

from typing import TypedDict

PRICING_UPDATED = "2026-12-06"


class Price(TypedDict):
    input: float
    output: float


# key 使用小写模型名前缀，便于匹配带日期后缀或带厂商前缀的模型
PRICING: dict[str, Price] = {
    # OpenAI
    "gpt-6.2-astra": {"input": 8.00, "output": 40.00},
    "gpt-6.2-sol": {"input": 2.00, "output": 10.00},
    "gpt-6-astra": {"input": 10.00, "output": 50.00},
    "gpt-6.1-sol": {"input": 2.00, "output": 10.00},
    "gpt-5.5": {"input": 5.00, "output": 30.00},
    "gpt-5.4": {"input": 2.50, "output": 15.00},
    "gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    "gpt-4.1": {"input": 2.00, "output": 8.00},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "o3": {"input": 2.00, "output": 8.00},
    "o4-mini": {"input": 1.10, "output": 4.40},
    # Anthropic
    "claude-opus-5-5": {"input": 4.00, "output": 20.00},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-opus-5": {"input": 5.00, "output": 25.00},
    "claude-sonnet-5": {"input": 2.00, "output": 10.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-5": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4": {"input": 3.00, "output": 15.00},
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "claude-opus-4-1": {"input": 15.00, "output": 75.00},
    "claude-3-7-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3-5-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3-5-haiku": {"input": 0.80, "output": 4.00},
    # DeepSeek（高峰时段、缓存未命中）
    "deepseek-flash": {"input": 0.30, "output": 1.20},
    "deepseek-v4-flash": {"input": 0.30, "output": 1.20},
    "deepseek-v4-pro": {"input": 1.32, "output": 3.96},
    "deepseek-chat": {"input": 0.27, "output": 1.10},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    # Qwen（国际站基础档）
    "qwen3.8-max": {"input": 2.00, "output": 6.00},
    "qwen3.7-max": {"input": 2.50, "output": 7.50},
    "qwen-max": {"input": 1.60, "output": 6.40},
    "qwen3.7-plus": {"input": 0.40, "output": 1.60},
    "qwen-plus": {"input": 0.40, "output": 1.20},
    # Gemini（当前标准价）
    "gemini-4-argon": {"input": 4.00, "output": 20.00},
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75},
    "gemini-3.6-flash": {"input": 0.75, "output": 3.75},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
}

# 长前缀优先，避免 gpt-4o 抢先匹配 gpt-4o-mini
_PREFIXES = sorted(PRICING, key=len, reverse=True)


def match_model(model: str | None) -> str | None:
    """返回命中的价格表 key，未收录返回 None。"""
    if not model:
        return None
    name = model.strip().lower()
    if name in PRICING:
        return name
    for prefix in _PREFIXES:
        if name.startswith(prefix) or prefix in name:
            return prefix
    return None


def compute_cost(
    model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
) -> tuple[float, bool]:
    """计算一次调用的成本，返回 (cost, cost_known)。

    - 模型未收录：cost=0，cost_known=False
    - 模型已收录但缺少 usage：cost=0，cost_known=False
    """
    key = match_model(model)
    if key is None or (prompt_tokens is None and completion_tokens is None):
        return 0.0, False
    price = PRICING[key]
    prompt = max(int(prompt_tokens or 0), 0)
    completion = max(int(completion_tokens or 0), 0)
    cost = (prompt * price["input"] + completion * price["output"]) / 1_000_000
    return round(cost, 8), True
