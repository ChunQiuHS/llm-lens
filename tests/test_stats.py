"""统计聚合、分页、CSV、看板与健康检查。"""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from typing import Any

import httpx

from app import db
from app.db import iso, utc_now
from tests.conftest import app_client, make_record


async def test_stats_aggregation(build_app: Any) -> None:
    app = build_app(lambda request: httpx.Response(200))
    async with app_client(app) as client:
        now = utc_now()
        db.insert_calls(
            app.state.settings.db_path,
            [
                make_record(
                    latency_ms=100,
                    cost=0.001,
                    total_tokens=100,
                    created_at=iso(now),
                ),
                make_record(
                    latency_ms=200,
                    cost=0.002,
                    total_tokens=200,
                    status=500,
                    error="boom",
                    created_at=iso(now - timedelta(days=1)),
                ),
                make_record(
                    model="gpt-4o-mini",
                    latency_ms=300,
                    cost=0.003,
                    total_tokens=300,
                    created_at=iso(now - timedelta(days=2)),
                ),
                # 窗口外，不应计入
                make_record(
                    latency_ms=900,
                    cost=9.0,
                    total_tokens=9000,
                    created_at=iso(now - timedelta(days=10)),
                ),
            ],
        )

        response = await client.get("/api/stats?days=7")
        assert response.status_code == 200
        stats = response.json()

        assert stats["days"] == 7
        assert stats["totals"]["calls"] == 3
        assert stats["totals"]["tokens"] == 600
        assert stats["totals"]["cost"] == 0.006
        assert stats["totals"]["error_rate"] == 0.3333

        by_model = {row["model"]: row for row in stats["by_model"]}
        assert by_model["gpt-4o"]["calls"] == 2
        assert by_model["gpt-4o"]["tokens"] == 300
        assert by_model["gpt-4o"]["cost"] == 0.003
        assert by_model["gpt-4o"]["errors"] == 1
        assert by_model["gpt-4o-mini"]["calls"] == 1

        assert len(stats["by_day"]) == 7
        assert stats["by_day"][-1]["date"] == now.date().isoformat()
        assert stats["by_day"][-1]["calls"] == 1
        assert stats["by_day"][-2]["calls"] == 1
        assert stats["by_day"][-3]["calls"] == 1

        assert stats["latency"]["p50"] == 200
        assert stats["latency"]["p95"] == 300
        assert stats["latency"]["samples"] == 3


async def test_calls_pagination_filter_and_detail(build_app: Any) -> None:
    app = build_app(lambda request: httpx.Response(200))
    async with app_client(app) as client:
        now = utc_now()
        db.insert_calls(
            app.state.settings.db_path,
            [
                make_record(project="web", created_at=iso(now)),
                make_record(project="web", created_at=iso(now - timedelta(minutes=1))),
                make_record(project="cli", created_at=iso(now - timedelta(minutes=2))),
            ],
        )

        first_page = (await client.get("/api/calls?limit=2&offset=0")).json()
        assert len(first_page) == 2
        second_page = (await client.get("/api/calls?limit=2&offset=2")).json()
        assert len(second_page) == 1
        assert first_page[0]["created_at"] >= second_page[0]["created_at"]

        filtered = (await client.get("/api/calls?project=web")).json()
        assert len(filtered) == 2
        assert all(row["project"] == "web" for row in filtered)

        detail = (await client.get(f"/api/calls/{first_page[0]['id']}")).json()
        assert detail["id"] == first_page[0]["id"]

        missing = await client.get("/api/calls/999999")
        assert missing.status_code == 404


async def test_export_csv(build_app: Any) -> None:
    app = build_app(lambda request: httpx.Response(200))
    async with app_client(app) as client:
        db.insert_calls(
            app.state.settings.db_path,
            [
                make_record(project="web", preview="hello, world"),
                make_record(project="cli", created_at=iso(utc_now() - timedelta(hours=1))),
            ],
        )

        response = await client.get("/api/export.csv")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]

        rows = list(csv.reader(io.StringIO(response.text)))
        assert rows[0][0] == "id"
        assert "trace_id" in rows[0]
        assert "preview" in rows[0]
        assert len(rows) == 3
        preview_index = rows[0].index("preview")
        assert any(row[preview_index] == "hello, world" for row in rows[1:])


async def test_dashboard_and_healthz(build_app: Any) -> None:
    app = build_app(lambda request: httpx.Response(200))
    async with app_client(app) as client:
        page = await client.get("/")
        assert page.status_code == 200
        body = page.text
        assert "<!doctype html>" in body
        assert "llm-lens" in body
        assert "/api/stats?days=7" in body
        assert "setInterval(refresh, 5000)" in body
        assert "cdn." not in body.lower()
        assert "<script src" not in body

        health = await client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["db"] == "ok"
