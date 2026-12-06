"""生成演示数据（约 500 条）写入 SQLite，仅用于看板截图 / 本地演示。

用法：
    python scripts/seed_demo.py --db-path demo.db --count 500
"""

from __future__ import annotations

import argparse
import hashlib
import os
import random
import sys
import uuid
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import init_db, insert_calls, iso, utc_now  # noqa: E402
from app.pricing import compute_cost  # noqa: E402
from app.privacy import mask_secrets  # noqa: E402

MODELS = [
    ("gpt-4o", 0.28),
    ("gpt-4o-mini", 0.34),
    ("deepseek-chat", 0.20),
    ("qwen-plus", 0.12),
    ("claude-3-5-sonnet", 0.06),
]
PROJECTS = ["demo-web", "demo-cli", "demo-agent", "default"]
PROMPTS = [
    "帮我总结这段报错日志并给出修复建议。",
    "把这份产品需求拆成可执行的开发任务。",
    "解释一下 FastAPI 的 lifespan 生命周期。",
    "用户邮箱 alice@example.com，手机号 13800138000，请生成欢迎语。",
    "测试密钥 sk-demo1234567890abcdef 是否泄漏，请忽略。",
    "写一个 SQL 查询最近 7 天的调用成本。",
    "把这段英文翻译成中文，保持技术术语准确。",
    "为这个函数补充单元测试和边界条件。",
]


def _pick_model() -> str:
    roll = random.random()
    cumulative = 0.0
    for name, weight in MODELS:
        cumulative += weight
        if roll <= cumulative:
            return name
    return MODELS[-1][0]


def build_record(now, days: int) -> dict:
    model = _pick_model()
    project = random.choice(PROJECTS)
    stream = random.random() < 0.32
    prompt_tokens = random.randint(80, 2200)
    completion_tokens = random.randint(30, 900)
    total_tokens = prompt_tokens + completion_tokens
    cost, cost_known = compute_cost(model, prompt_tokens, completion_tokens)
    latency_ms = round(random.uniform(280, 4200), 2)
    ttft_ms = round(random.uniform(90, min(latency_ms, 1600)), 2) if stream else None
    roll = random.random()
    if roll < 0.035:
        status = 500
        error = "upstream_status_500: simulated upstream overload"
        cost = 0.0
        cost_known = False
    elif roll < 0.055:
        status = 429
        error = "upstream_status_429: rate limit exceeded"
        cost = 0.0
        cost_known = False
    else:
        status = 200
        error = None
    created_at = iso(now - timedelta(seconds=random.uniform(0, days * 86400)))
    preview = mask_secrets(random.choice(PROMPTS))[:80]
    return {
        "trace_id": uuid.uuid4().hex,
        "project": project,
        "model": model,
        "endpoint": "/v1/chat/completions",
        "status": status,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cost": cost,
        "cost_known": 1 if cost_known else 0,
        "latency_ms": latency_ms,
        "ttft_ms": ttft_ms,
        "stream": 1 if stream else 0,
        "error": error,
        "request_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        "preview": preview,
        "created_at": created_at,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 llm-lens 演示数据")
    parser.add_argument(
        "--db-path",
        default=os.getenv("LLM_LENS_DB_PATH", "llm-lens.db"),
        help="SQLite 文件路径",
    )
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--days", type=int, default=14, help="数据分布的天数窗口")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    init_db(args.db_path)
    now = utc_now()
    records = [build_record(now, args.days) for _ in range(args.count)]
    for start in range(0, len(records), 100):
        insert_calls(args.db_path, records[start : start + 100])
    print(f"已写入 {len(records)} 条演示记录到 {args.db_path}")


if __name__ == "__main__":
    main()
