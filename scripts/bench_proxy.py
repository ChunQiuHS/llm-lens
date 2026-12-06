"""压测：直连假上游 vs 经 llm-lens 代理，各 N 次，输出 P50/P95 与额外开销 JSON。

默认自动拉起假上游（8899）与代理（8787），压测结束后自动清理临时数据库。
已有服务时可加 --no-spawn。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def percentile(values: list[float], p: float) -> float | None:
    """最近秩法。"""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(p * len(ordered)) - 1)
    return ordered[index]


def summarize(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "p50_ms": None, "p95_ms": None, "mean_ms": None}
    return {
        "count": len(values),
        "p50_ms": round(percentile(values, 0.50), 2),
        "p95_ms": round(percentile(values, 0.95), 2),
        "mean_ms": round(statistics.fmean(values), 2),
        "min_ms": round(min(values), 2),
        "max_ms": round(max(values), 2),
    }


def start_process(command: list[str], env: dict[str, str] | None = None) -> subprocess.Popen:
    return subprocess.Popen(
        command,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


async def wait_ready(url: str, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    last_error = "timeout"
    async with httpx.AsyncClient(timeout=1.5) as client:
        while time.monotonic() < deadline:
            try:
                response = await client.get(url)
                if response.status_code == 200:
                    return True
                last_error = f"HTTP {response.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)
            await asyncio.sleep(0.25)
    print(f"等待 {url} 就绪失败：{last_error}", file=sys.stderr)
    return False


async def measure(
    base_url: str,
    count: int,
    concurrency: int,
    model: str,
) -> list[float]:
    url = base_url.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "benchmark ping"}],
        "max_tokens": 16,
        "stream": False,
    }
    limits = httpx.Limits(
        max_connections=concurrency,
        max_keepalive_connections=concurrency,
    )
    latencies: list[float] = []

    async def one(client: httpx.AsyncClient) -> None:
        started = time.perf_counter()
        response = await client.post(
            url,
            json=payload,
            headers={"Authorization": "Bearer bench-local"},
        )
        elapsed = (time.perf_counter() - started) * 1000
        response.raise_for_status()
        _ = response.content
        latencies.append(elapsed)

    async with httpx.AsyncClient(timeout=60.0, limits=limits) as client:
        for _ in range(min(10, count)):
            await one(client)
        latencies.clear()

        async def worker(times: int) -> None:
            for _ in range(times):
                await one(client)

        base, extra = divmod(count, concurrency)
        await asyncio.gather(
            *[worker(base + (1 if index < extra else 0)) for index in range(concurrency)]
        )
    return latencies


async def run(args: argparse.Namespace) -> int:
    upstream_url = f"http://127.0.0.1:{args.upstream_port}"
    proxy_url = f"http://127.0.0.1:{args.proxy_port}"
    processes: list[subprocess.Popen] = []
    db_dir: str | None = None

    try:
        if not args.no_spawn:
            processes.append(
                start_process(
                    [
                        PYTHON,
                        "scripts/fake_upstream.py",
                        "--port",
                        str(args.upstream_port),
                        "--delay-ms",
                        str(args.delay_ms),
                    ]
                )
            )
            if not await wait_ready(upstream_url + "/healthz"):
                print("假上游启动失败（端口可能被占用）", file=sys.stderr)
                return 2

            db_dir = tempfile.mkdtemp(prefix="llm-lens-bench-")
            env = os.environ.copy()
            env["LLM_LENS_UPSTREAM"] = upstream_url
            env["LLM_LENS_DB_PATH"] = str(Path(db_dir) / "bench.db")
            env["LLM_LENS_RETENTION_DAYS"] = "0"
            processes.append(
                start_process(
                    [
                        PYTHON,
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(args.proxy_port),
                        "--log-level",
                        "warning",
                    ],
                    env=env,
                )
            )
            if not await wait_ready(proxy_url + "/healthz"):
                print("代理启动失败（端口可能被占用）", file=sys.stderr)
                return 2
        else:
            if not (
                await wait_ready(upstream_url + "/healthz")
                and await wait_ready(proxy_url + "/healthz")
            ):
                return 2

        direct = await measure(
            upstream_url, args.count, args.concurrency, args.model
        )
        proxied = await measure(
            proxy_url, args.count, args.concurrency, args.model
        )

        direct_summary = summarize(direct)
        proxy_summary = summarize(proxied)
        result = {
            "config": {
                "count": args.count,
                "concurrency": args.concurrency,
                "model": args.model,
                "upstream": upstream_url,
                "proxy": proxy_url,
                "mode": "external" if args.no_spawn else "spawned",
                "fake_upstream_delay_ms": None if args.no_spawn else args.delay_ms,
            },
            "direct": direct_summary,
            "proxy": proxy_summary,
            "overhead": {
                "p50_ms": round(proxy_summary["p50_ms"] - direct_summary["p50_ms"], 2),
                "p95_ms": round(proxy_summary["p95_ms"] - direct_summary["p95_ms"], 2),
                "mean_ms": round(proxy_summary["mean_ms"] - direct_summary["mean_ms"], 2),
            },
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        for process in reversed(processes):
            stop_process(process)
        if db_dir:
            for _ in range(10):
                try:
                    shutil.rmtree(db_dir)
                    break
                except OSError:
                    time.sleep(0.2)


def main() -> None:
    parser = argparse.ArgumentParser(description="对比直连与经代理的延迟")
    parser.add_argument("--count", type=int, default=200, help="每组的请求数")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--model", default="gpt-4o-mini")
    parser.add_argument("--upstream-port", type=int, default=8899)
    parser.add_argument("--proxy-port", type=int, default=8787)
    parser.add_argument(
        "--delay-ms",
        type=float,
        default=3.0,
        help="自动拉起的假上游的固定延迟（毫秒）",
    )
    parser.add_argument(
        "--no-spawn",
        action="store_true",
        help="使用已启动的服务，不自动拉起进程",
    )
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count 必须 >= 1")
    if args.concurrency < 1:
        parser.error("--concurrency 必须 >= 1")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
