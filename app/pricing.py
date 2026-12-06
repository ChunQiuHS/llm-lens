"""模型计费：单位为美元 / 每百万 token（输入, 输出）。

价格会随供应商调整，这里只作为量级参考；未收录模型记 0 并标记 cost_known=0。
"""

from __future__ import annotations

from typing import TypedDict


class Price(TypedDict):
    input: float
    output: float


# key 使用小写模型名前缀，便于匹配带日期后缀或带厂商前缀的模型
PRICING: dict[str, Price] = {
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "deepseek-chat": {"input": 0.27, "output": 1.10},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    "qwen-plus": {"input": 0.40, "output": 1.20},
    "claude-opus-4-1": {"input": 15.00, "output": 75.00},
    "claude-sonnet-4-5": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4": {"input": 3.00, "output": 15.00},
    "claude-3-7-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3-5-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3-5-haiku": {"input": 0.80, "output": 4.00},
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
